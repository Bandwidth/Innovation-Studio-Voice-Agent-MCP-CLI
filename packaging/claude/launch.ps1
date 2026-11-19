$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0

function Write-LaunchTrace([string] $Stage, [hashtable] $Details = @{}) {
    if (-not $env:HARMONY_LAUNCH_TRACE) { return }
    $record = @{ stage = $Stage; pid = $PID; time = [DateTime]::UtcNow.ToString('o') }
    foreach ($key in $Details.Keys) { $record[$key] = $Details[$key] }
    [IO.File]::AppendAllText($env:HARMONY_LAUNCH_TRACE, (($record | ConvertTo-Json -Compress -Depth 5) + "`n"), [Text.UTF8Encoding]::new($false))
}

Write-LaunchTrace 'script-start' @{ arguments = @($args); shell = $PSVersionTable.PSVersion.ToString() }
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$OutputEncoding = [Console]::OutputEncoding
Write-LaunchTrace 'installer-start'
$harmonyExecutable = & (Join-Path $PSScriptRoot 'install-runtime.ps1')
Write-LaunchTrace 'installer-returned' @{ executable = $harmonyExecutable; exit_code = $LASTEXITCODE; arguments = @($args) }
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
Write-LaunchTrace 'process-start' @{
    executable = $start.FileName; command_line = $start.Arguments
    input_redirected = [Console]::IsInputRedirected; output_redirected = [Console]::IsOutputRedirected
    error_redirected = [Console]::IsErrorRedirected
}
$process = $null
try {
    $process = [Diagnostics.Process]::Start($start)
    Write-LaunchTrace 'child-started' @{ child_pid = $process.Id }
    Write-LaunchTrace 'wait-start'
    $process.WaitForExit()
    $exitCode = $process.ExitCode
    Write-LaunchTrace 'child-exited' @{ child_pid = $process.Id; exit_code = $exitCode }
} catch {
    Write-LaunchTrace 'launch-error' @{ error_type = $_.Exception.GetType().FullName; message = $_.Exception.Message; stack = $_.ScriptStackTrace }
    throw
} finally {
    if ($null -ne $process) { $process.Dispose() }
}
exit $exitCode
