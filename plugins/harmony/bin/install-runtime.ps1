param([switch] $Cached)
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

function Test-Runtime([string] $Entry, [string] $Digest) {
    foreach ($path in @($Entry, (Join-Path $Entry 'harmony.exe'), (Join-Path $Entry '_internal'), (Join-Path $Entry '.complete'))) {
        Assert-PlainPath $path
    }
    return (Test-Path -LiteralPath (Join-Path $Entry 'harmony.exe') -PathType Leaf) -and
        (Test-Path -LiteralPath (Join-Path $Entry '_internal') -PathType Container) -and
        (Test-Path -LiteralPath (Join-Path $Entry '.complete') -PathType Leaf) -and
        ([IO.File]::ReadAllText((Join-Path $Entry '.complete')).Trim() -ceq $Digest)
}

try {
    $architecture = $env:PROCESSOR_ARCHITECTURE
    if ($env:PROCESSOR_ARCHITEW6432) { $architecture = $env:PROCESSOR_ARCHITEW6432 }
    if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT -or $architecture -ne 'AMD64') {
        throw 'Setup requires Windows x86_64.'
    }
    if (-not $env:LOCALAPPDATA -or -not [IO.Path]::IsPathRooted($env:LOCALAPPDATA)) {
        throw 'LOCALAPPDATA must identify an absolute user directory.'
    }
    $target = 'windows-x86_64'
    $app = Join-Path $env:LOCALAPPDATA 'Harmony'
    $cache = Join-Path $app 'runtimes'
    Assert-PlainPath $app
    Assert-PlainPath $cache
    [void][IO.Directory]::CreateDirectory($cache)
    $selection = Join-Path $cache "current-$target"
    $lock = "$selection.setup-lock"
    Assert-PlainPath $lock
    Assert-PlainPath $selection
    if ((Test-Path -LiteralPath $selection) -and -not (Test-Path -LiteralPath $selection -PathType Leaf)) {
        throw 'The cache selection must be a regular file.'
    }
    $deadline = [DateTime]::UtcNow.AddSeconds(150)
    while ($null -eq $lockStream) {
        try { $lockStream = [IO.File]::Open($lock, [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None) }
        catch [IO.IOException] {
            if ([DateTime]::UtcNow -ge $deadline) { throw 'Timed out waiting for another installation.' }
            Start-Sleep -Seconds 1
        }
    }
    $ready = $false
    $version = $null
    $digest = $null
    $entry = $null
    if (Test-Path -LiteralPath $selection -PathType Leaf) {
        $saved = [regex]::Match([IO.File]::ReadAllText($selection), '\A([A-Za-z0-9][A-Za-z0-9.+-]*)\t([0-9a-f]{64})(?:\r?\n)?\z')
        if ($saved.Success) {
            $version = $saved.Groups[1].Value
            $digest = $saved.Groups[2].Value
            $entry = Join-Path $cache "$version-$target-$digest"
            $ready = Test-Runtime $entry $digest
        }
    }
    if (-not $Cached -or -not $ready) {
        $staging = Join-Path $cache ('.install-' + [Guid]::NewGuid().ToString('N'))
        [void][IO.Directory]::CreateDirectory($staging)
        $repository = 'https://github.com/Bandwidth/Innovation-Studio-Voice-Agent-MCP-CLI'
        $resolved = @(& curl.exe --disable --fail --silent --show-error --head --location --proto '=https' --proto-redir '=https' `
            --max-redirs 5 --connect-timeout 10 --max-time 30 --output NUL --write-out '%{url_effective}' "$repository/releases/latest")
        if ($LASTEXITCODE -ne 0) { throw 'The latest release could not be resolved. Check network access and release availability.' }
        $resolvedUrl = ($resolved -join "`n") -creplace '%2[Bb]', '+'
        $latest = [regex]::Match($resolvedUrl, '\A' + [regex]::Escape("$repository/releases/tag/v") + '([A-Za-z0-9][A-Za-z0-9.+-]*)\z')
        if (-not $latest.Success) { throw 'Unexpected latest release URL or version.' }
        if (-not $ready -or $version -cne $latest.Groups[1].Value) {
            $version = $latest.Groups[1].Value
            $stem = "harmony-$version-$target"
            $url = "$repository/releases/download/v$version/$stem.zip"
            $checksumFile = Join-Path $staging 'checksum'
            & curl.exe --disable --fail --silent --show-error --location --proto '=https' --proto-redir '=https' `
                --max-redirs 5 --connect-timeout 10 --max-time 30 --max-filesize 4096 --output $checksumFile "$url.sha256"
            if ($LASTEXITCODE -ne 0) { throw 'The runtime checksum could not be downloaded. Check release availability for this platform.' }
            if ((Get-Item -LiteralPath $checksumFile).Length -gt 4096) { throw 'The runtime checksum sidecar is too large.' }
            $checksumText = [IO.File]::ReadAllText($checksumFile)
            $checksumMatch = [regex]::Match($checksumText, '\A([0-9a-f]{64})  ' + [regex]::Escape("$stem.zip") + '(?:\r?\n)?\z')
            if (-not $checksumMatch.Success) { throw 'Invalid runtime checksum sidecar.' }
            $digest = $checksumMatch.Groups[1].Value
            $entry = Join-Path $cache "$version-$target-$digest"
            if (-not (Test-Runtime $entry $digest)) {
                $archive = Join-Path $staging 'archive.zip'
                [Console]::Error.WriteLine("Harmony: downloading $version for $target.")
                & curl.exe --disable --fail --silent --show-error --location --proto '=https' --proto-redir '=https' `
                    --max-redirs 5 --connect-timeout 10 --max-time 120 --max-filesize 134217728 --output $archive $url
                if ($LASTEXITCODE -ne 0) { throw 'The runtime could not be downloaded.' }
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
            $pending = Join-Path $staging 'current'
            [IO.File]::WriteAllText($pending, "$version`t$digest`n", [Text.UTF8Encoding]::new($false))
            Assert-PlainPath $selection
            if (Test-Path -LiteralPath $selection) { [IO.File]::Replace($pending, $selection, $null) }
            else { [IO.File]::Move($pending, $selection) }
        }
    }
    Write-Output (Join-Path $entry 'harmony.exe')
} catch {
    [Console]::Error.WriteLine('Harmony: ' + $_.Exception.Message)
    exit 1
} finally {
    if ($staging -and (Test-Path -LiteralPath $staging)) { Remove-Item -LiteralPath $staging -Recurse -Force -ErrorAction SilentlyContinue }
    if ($null -ne $lockStream) { $lockStream.Dispose() }
}
exit 0
