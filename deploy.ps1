# Deploys the MultiAgency bot to a Linux VPS (Contabo, Ubuntu/Debian).
#
# Usage (from this folder, in PowerShell):
#   .\deploy.ps1 -VpsHost 203.0.113.10
#   .\deploy.ps1 -VpsHost 203.0.113.10 -User root
#
# You'll be asked for the VPS password a few times unless you've set up
# SSH key auth (recommended: ssh-keygen, then ssh-copy-id root@<ip>).
#
# Safe to re-run: every run pushes the latest code and restarts the service.

param(
    [Parameter(Mandatory = $true)][string]$VpsHost,
    [string]$User = "root"
)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$target = "$User@$VpsHost"

# Telegram allows only ONE process polling per bot token, so stop any
# locally running copy before the VPS takes over.
Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
    Where-Object { $_.CommandLine -like "*bot.py*" } |
    ForEach-Object {
        Write-Host "Stopping local bot (PID $($_.ProcessId)) - the VPS will take over polling."
        Stop-Process -Id $_.ProcessId -Force
    }

Write-Host "==> Copying files to $target"
ssh $target "mkdir -p /opt/multiagency-bot/deploy"
scp bot.py db.py config.py messages.py agent.py requirements.txt .env "${target}:/opt/multiagency-bot/"
scp deploy/setup-vps.sh deploy/multiagency-bot.service "${target}:/opt/multiagency-bot/deploy/"

# Ship the local database too (registered contributors), but never
# overwrite one that already exists on the server.
if (Test-Path "multiagency.db") {
    ssh $target "test -f /opt/multiagency-bot/multiagency.db" 2>$null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "==> Copying local database (first deploy)"
        scp multiagency.db "${target}:/opt/multiagency-bot/"
    } else {
        Write-Host "==> Server already has a database - leaving it untouched."
    }
}

Write-Host "==> Running setup on the VPS"
# Strip Windows line endings from the shell/service files before running.
ssh $target "sed -i 's/\r$//' /opt/multiagency-bot/deploy/setup-vps.sh /opt/multiagency-bot/deploy/multiagency-bot.service /opt/multiagency-bot/.env && bash /opt/multiagency-bot/deploy/setup-vps.sh"

Write-Host ""
Write-Host "Deployed. The bot now runs 24/7 on the VPS and restarts itself on crashes/reboots."
Write-Host "Logs:        ssh $target journalctl -u multiagency-bot -f"
Write-Host "Redeploy:    .\deploy.ps1 -VpsHost $VpsHost"
