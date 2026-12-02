$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0
$ProgressPreference = 'SilentlyContinue'

$harmonyExecutable = & (Join-Path $PSScriptRoot 'install-runtime.ps1') -Cached
if ($LASTEXITCODE -ne 0 -or -not $harmonyExecutable) { exit 1 }

function ConvertTo-NativeArgument([string] $Value) {
    $escaped = [regex]::Replace($Value, '(\\*)"', '$1$1\"')
    if ($Value.Length -gt 0 -and $Value -notmatch '\s') { return $escaped }
    $escaped = [regex]::Replace($escaped, '(\\+)$', '$1$1')
    return '"' + $escaped + '"'
}

# Redirecting stderr makes .NET Framework explicitly pass the parent's stdin/stdout handles.
# Copy stderr as bytes so PowerShell cannot reformat or re-encode native output.
$start = New-Object Diagnostics.ProcessStartInfo
$start.FileName = $harmonyExecutable
$start.Arguments = (@($args | ForEach-Object { ConvertTo-NativeArgument $_ }) -join ' ')
$start.UseShellExecute = $false
$start.CreateNoWindow = $true
$start.RedirectStandardError = $true
$process = $null
try {
    $process = [Diagnostics.Process]::Start($start)
    $stderrCopy = $process.StandardError.BaseStream.CopyToAsync([Console]::OpenStandardError())
    $process.WaitForExit()
    $exitCode = $process.ExitCode
    [void] $stderrCopy.GetAwaiter().GetResult()
} finally {
    if ($null -ne $process) { $process.Dispose() }
}
exit $exitCode
