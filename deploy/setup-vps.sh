#!/usr/bin/env bash
# Runs ON the VPS (deploy.ps1 calls it). Installs Python, sets up the venv,
# installs the systemd service, and starts the bot. Safe to re-run: it
# updates dependencies and restarts the service on every deploy.
set -euo pipefail

APP=/opt/multiagency-bot

echo "==> Installing system packages"
apt-get update -qq
apt-get install -y -qq python3 python3-venv >/dev/null

echo "==> Setting up virtualenv + dependencies"
if [ ! -d "$APP/.venv" ]; then
    python3 -m venv "$APP/.venv"
fi
"$APP/.venv/bin/pip" install --quiet --upgrade pip
"$APP/.venv/bin/pip" install --quiet -r "$APP/requirements.txt"

echo "==> Installing systemd service"
cp "$APP/deploy/multiagency-bot.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable multiagency-bot >/dev/null 2>&1
systemctl restart multiagency-bot

sleep 3
echo "==> Service status:"
systemctl --no-pager --lines=8 status multiagency-bot
echo
echo "Done. Follow logs any time with:  journalctl -u multiagency-bot -f"
