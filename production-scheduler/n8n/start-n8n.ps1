# Run n8n without Docker (needs Node.js 24+). Reads settings from n8n\.env next to this script.
# Usage:  powershell -ExecutionPolicy Bypass -File n8n\start-n8n.ps1
$envFile = Join-Path $PSScriptRoot ".env"
if (-not (Test-Path $envFile)) { Write-Error "Copy n8n\.env.example to n8n\.env first."; exit 1 }
Get-Content $envFile | ForEach-Object {
    if ($_ -match '^\s*([A-Z0-9_]+)\s*=\s*(.*)$') { [Environment]::SetEnvironmentVariable($Matches[1], $Matches[2].Trim('"'), "Process") }
}
$env:N8N_BLOCK_ENV_ACCESS_IN_NODE = "false"
$env:N8N_DIAGNOSTICS_ENABLED = "false"
$env:N8N_PERSONALIZATION_ENABLED = "false"
$env:N8N_LISTEN_ADDRESS = "127.0.0.1"
if (-not $env:TZ) { $env:TZ = $env:GENERIC_TIMEZONE }
npx --yes n8n@2.50.7 start
