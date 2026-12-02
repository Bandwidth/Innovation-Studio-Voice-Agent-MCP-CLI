$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$staging = $null
$lockStream = $null

function Assert-PlainPath([string] $Path) {
    if (Test-Path -LiteralPath $Path) {
        if ((Get-Item -LiteralPath $Path -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw 'Harmony cache paths must not be reparse points.'
        }
    }
}

try {
    $architecture = $env:PROCESSOR_ARCHITECTURE
    if ($env:PROCESSOR_ARCHITEW6432) { $architecture = $env:PROCESSOR_ARCHITEW6432 }
    if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT -or $architecture -ne 'AMD64') {
        throw 'Setup requires Windows x86_64.'
    }
    $plugin = Split-Path -Parent $PSScriptRoot
    $rows = @([IO.File]::ReadAllLines((Join-Path $plugin 'runtime.tsv')) | ForEach-Object {
        if ($_ -and -not $_.StartsWith('#')) {
            $fields = $_.Split("`t")
            if ($fields.Count -ge 2 -and $fields[1] -eq 'windows-x86_64') { ,$fields }
        }
    })
    if ($rows.Count -ne 1 -or $rows[0].Count -ne 4) { throw 'The catalog must select exactly one Windows runtime.' }
    $version, $target, $digest, $url = $rows[0]
    if ($version -cnotmatch '^[A-Za-z0-9][A-Za-z0-9.+-]*$') { throw 'Invalid runtime version.' }
    if ($digest -cne 'release' -and $digest -cnotmatch '^[0-9a-f]{64}$') { throw 'Invalid runtime SHA-256.' }
    $stem = "harmony-$version-$target"
    $expectedUrl = "https://github.com/Bandwidth/Innovation-Studio-Voice-Agent-MCP-CLI/releases/download/v$version/$stem.zip"
    if ($url -cne $expectedUrl) { throw 'The catalog URL must identify the pinned GitHub Release archive.' }
    if (-not $env:LOCALAPPDATA -or -not [IO.Path]::IsPathRooted($env:LOCALAPPDATA)) {
        throw 'LOCALAPPDATA must identify an absolute user directory.'
    }
    $app = Join-Path $env:LOCALAPPDATA 'Harmony'
    $cache = Join-Path $app 'runtimes'
    Assert-PlainPath $app
    Assert-PlainPath $cache
    [void][IO.Directory]::CreateDirectory($cache)
    $key = "$version-$target"
    if ($digest -cne 'release') { $key += "-$digest" }
    $entry = Join-Path $cache $key
    $lock = "$entry.setup-lock"
    Assert-PlainPath $lock
    $deadline = [DateTime]::UtcNow.AddSeconds(150)
    while ($null -eq $lockStream) {
        try { $lockStream = [IO.File]::Open($lock, [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None) }
        catch [IO.IOException] {
            if ([DateTime]::UtcNow -ge $deadline) { throw 'Timed out waiting for another installation.' }
            Start-Sleep -Seconds 1
        }
    }
    Assert-PlainPath $entry
    $executable = Join-Path $entry 'harmony.exe'
    $internal = Join-Path $entry '_internal'
    $marker = Join-Path $entry '.complete'
    Assert-PlainPath $executable
    Assert-PlainPath $internal
    Assert-PlainPath $marker
    $ready = (Test-Path -LiteralPath $executable -PathType Leaf) -and
        (Test-Path -LiteralPath $internal -PathType Container) -and
        (Test-Path -LiteralPath $marker -PathType Leaf)
    if ($ready) {
        $completedDigest = [IO.File]::ReadAllText($marker).Trim()
        if ($digest -ceq 'release') {
            $ready = $completedDigest -cmatch '\A[0-9a-f]{64}\z'
            if ($ready) { $digest = $completedDigest }
        } else { $ready = $completedDigest -ceq $digest }
    }
    if (-not $ready) {
        $staging = Join-Path $cache ('.install-' + [Guid]::NewGuid().ToString('N'))
        [void][IO.Directory]::CreateDirectory($staging)
        if ($digest -ceq 'release') {
            $checksumFile = Join-Path $staging 'checksum'
            & curl.exe --disable --fail --silent --show-error --location --proto '=https' --proto-redir '=https' `
                --max-redirs 5 --connect-timeout 10 --max-time 30 --max-filesize 4096 --output $checksumFile "$url.sha256"
            if ($LASTEXITCODE -ne 0) { throw 'The runtime checksum could not be downloaded. Check release availability.' }
            if ((Get-Item -LiteralPath $checksumFile).Length -gt 4096) { throw 'The runtime checksum sidecar is too large.' }
            $checksumText = [IO.File]::ReadAllText($checksumFile)
            $checksumMatch = [regex]::Match($checksumText, '\A([0-9a-f]{64})  ' + [regex]::Escape("$stem.zip") + '(?:\r?\n)?\z')
            if (-not $checksumMatch.Success) { throw 'Invalid runtime checksum sidecar.' }
            $digest = $checksumMatch.Groups[1].Value
        }
        $archive = Join-Path $staging 'archive.zip'
        [Console]::Error.WriteLine("Harmony: downloading $version for $target.")
        & curl.exe --disable --fail --silent --show-error --location --proto '=https' --proto-redir '=https' `
            --max-redirs 5 --connect-timeout 10 --max-time 120 --max-filesize 134217728 --output $archive $url
        if ($LASTEXITCODE -ne 0) { throw 'The pinned runtime could not be downloaded.' }
        if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLowerInvariant() -cne $digest) {
            throw 'Runtime checksum verification failed; nothing was installed.'
        }
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        $zip = [IO.Compression.ZipFile]::OpenRead($archive)
        try {
            $seen = New-Object 'System.Collections.Generic.HashSet[string]' ([StringComparer]::OrdinalIgnoreCase)
            foreach ($member in $zip.Entries) {
                $name = $member.FullName.TrimEnd('/')
                if (-not ($name -ceq $stem -or $name.StartsWith("$stem/", [StringComparison]::Ordinal))) {
                    throw 'Unexpected archive root.'
                }
                if ($name.Contains('\') -or $name.Contains(':') -or -not $seen.Add($name)) {
                    throw 'Unsafe or duplicate archive path.'
                }
                foreach ($part in $name.Split('/')) {
                    if (-not $part -or $part -eq '.' -or $part -eq '..' -or $part.EndsWith('.') -or $part.EndsWith(' ')) {
                        throw 'Unsafe archive path.'
                    }
                }
                $kind = ($member.ExternalAttributes -shr 16) -band 61440
                if ($kind -notin @(0, 32768, 16384)) { throw 'Archive links and special files are unsupported.' }
            }
        } finally { $zip.Dispose() }
        $unpacked = Join-Path $staging 'unpacked'
        [IO.Compression.ZipFile]::ExtractToDirectory($archive, $unpacked)
        $native = Join-Path $unpacked $stem
        $nativeExe = Join-Path $native 'harmony.exe'
        $nativeInternal = Join-Path $native '_internal'
        if (-not (Test-Path -LiteralPath $nativeExe -PathType Leaf) -or
            -not (Test-Path -LiteralPath $nativeInternal -PathType Container)) { throw 'Incomplete native runtime.' }
        if (Test-Path -LiteralPath (Join-Path $native '.complete')) { throw 'Reserved cache marker in archive.' }
        [IO.File]::WriteAllText((Join-Path $native '.complete'), $digest)
        if (Test-Path -LiteralPath $entry) { Remove-Item -LiteralPath $entry -Recurse -Force }
        Move-Item -LiteralPath $native -Destination $entry
    }
    Write-Output $executable
} catch {
    [Console]::Error.WriteLine('Harmony: ' + $_.Exception.Message)
    exit 1
} finally {
    if ($staging -and (Test-Path -LiteralPath $staging)) { Remove-Item -LiteralPath $staging -Recurse -Force -ErrorAction SilentlyContinue }
    if ($null -ne $lockStream) { $lockStream.Dispose() }
}
exit 0
