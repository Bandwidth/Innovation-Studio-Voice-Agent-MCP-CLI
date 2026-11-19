$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$OutputEncoding = [Console]::OutputEncoding
$harmonyExecutable = & (Join-Path $PSScriptRoot 'install-runtime.ps1')
if ($LASTEXITCODE -ne 0 -or -not $harmonyExecutable) { exit 1 }

function ConvertTo-NativeArgument([string] $Value) {
    $escaped = [regex]::Replace($Value, '(\\*)"', '$1$1\"')
    if ($Value.Length -gt 0 -and $Value -notmatch '\s') { return $escaped }
    $escaped = [regex]::Replace($escaped, '(\\+)$', '$1$1')
    return '"' + $escaped + '"'
}

# Inherit OS pipes directly; PowerShell's native-command pipeline is not a stdio relay.
$start = New-Object Diagnostics.ProcessStartInfo
$start.FileName = $harmonyExecutable
$start.Arguments = (@($args | ForEach-Object { ConvertTo-NativeArgument $_ }) -join ' ')
$start.UseShellExecute = $false
$start.CreateNoWindow = $true
$process = [Diagnostics.Process]::Start($start)
try {
    $process.WaitForExit()
    $exitCode = $process.ExitCode
} finally {
    $process.Dispose()
}
exit $exitCode
