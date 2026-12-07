# Registers Windows scheduled tasks for the current user:
#   BACabinet App     starts the Flask app at logon
#   BACabinet n8n     starts n8n at logon (only if n8n\.env exists)
#   BACabinet Backup  copies the database every day at 17:00, or at the next logon if the PC was off
# Run again after moving the folder. Logs go to production-scheduler\logs.
# Usage:   powershell -ExecutionPolicy Bypass -File setup-autostart.ps1
# Remove:  Get-ScheduledTask -TaskName "BACabinet*" | Unregister-ScheduledTask -Confirm:$false
$root = $PSScriptRoot
$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) { Write-Error "Create the virtual environment first (README step 1)."; exit 1 }
New-Item -ItemType Directory -Force (Join-Path $root "logs") | Out-Null

function Register-ShopTask($name, $command, $trigger, $settings) {
    # Hidden PowerShell window; output is appended to logs\<name>.log.
    $log = Join-Path $root "logs\$($name.Split(' ')[-1].ToLower()).log"
    $action = New-ScheduledTaskAction -Execute "powershell.exe" -WorkingDirectory $root `
        -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -Command `"& { $command } *>> '$log'`""
    Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
    Write-Host "Registered: $name"
}

$atLogon = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
# No time limit (the default stops tasks after 72 hours); restart if the process dies.
$server = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries

Register-ShopTask "BACabinet App" "& '$python' backend\app.py" $atLogon $server

if (Test-Path (Join-Path $root "n8n\.env")) {
    Register-ShopTask "BACabinet n8n" "& '$root\n8n\start-n8n.ps1'" $atLogon $server
} else {
    Write-Host "Skipped n8n: create n8n\.env first (README step 4), then run this script again."
}

$daily = New-ScheduledTaskTrigger -Daily -At 17:00
$once = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ShopTask "BACabinet Backup" "& '$python' backend\backup.py" $daily $once
