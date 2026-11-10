$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0
[Console]::InputEncoding = [Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$OutputEncoding = [Console]::OutputEncoding
$harmonyExecutable = & (Join-Path $PSScriptRoot 'install-runtime.ps1')
if ($LASTEXITCODE -ne 0 -or -not $harmonyExecutable) { exit 1 }
& $harmonyExecutable @args
exit $LASTEXITCODE
