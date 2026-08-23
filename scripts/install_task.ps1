param(
    [string]$ConfigPath = (Join-Path (Split-Path $PSScriptRoot -Parent) "config.json"),
    [string]$TaskName = "FreshApply Daemon"
)

$resolvedConfig = (Resolve-Path -LiteralPath $ConfigPath).Path
$workspace = Split-Path $resolvedConfig -Parent
$python = (Get-Command python -ErrorAction Stop).Source
$arguments = "-m freshapply daemon --config `"$resolvedConfig`""

$action = New-ScheduledTaskAction -Execute $python -Argument $arguments -WorkingDirectory $workspace
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet `
    -RestartCount 5 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit (New-TimeSpan -Days 3650) `
    -StartWhenAvailable
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Principal $principal `
    -Description "FreshApply local job radar, Telegram notifications, and localhost assistant API" `
    -Force

Write-Output "Registered '$TaskName' for $env:USERNAME using $resolvedConfig"
