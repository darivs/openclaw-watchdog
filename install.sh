#!/bin/bash
# Install OpenClaw Watchdog as a systemd service
set -euo pipefail

INSTALL_DIR="/opt/openclaw-watchdog"
SERVICE_FILE="/etc/systemd/system/openclaw-watchdog.service"
ENV_FILE="${INSTALL_DIR}/.env"

echo "=== Installing OpenClaw Watchdog ==="

# Create install directory
mkdir -p "$INSTALL_DIR"

# Copy watchdog script
cp watchdog.py "$INSTALL_DIR/watchdog.py"
chmod 755 "$INSTALL_DIR/watchdog.py"

# Create .env file if it doesn't exist
if [ ! -f "$ENV_FILE" ]; then
    cat > "$ENV_FILE" <<'ENVEOF'
TELEGRAM_BOT_TOKEN=your-bot-token-here
TELEGRAM_CHAT_ID=-your-chat-id
TELEGRAM_TOPIC_ID=0
ENVEOF
    chmod 600 "$ENV_FILE"
    echo "Created $ENV_FILE — edit it with your actual values!"
else
    echo "$ENV_FILE already exists, skipping"
fi

# Create systemd service
cat > "$SERVICE_FILE" <<'SVCEOF'
[Unit]
Description=OpenClaw Watchdog — monitors and auto-heals the OpenClaw container
After=docker.service
Wants=docker.service

[Service]
Type=simple
EnvironmentFile=/opt/openclaw-watchdog/.env
ExecStart=/usr/bin/python3 /opt/openclaw-watchdog/watchdog.py
Restart=on-failure
RestartSec=30
StandardOutput=journal
StandardError=journal

# Log directory
LogsDirectory=openclaw-watchdog

[Install]
WantedBy=multi-user.target
SVCEOF

echo "Created systemd service"

# Create log directory
mkdir -p /var/log/openclaw-watchdog

# Reload and enable
systemctl daemon-reload
systemctl enable openclaw-watchdog
systemctl start openclaw-watchdog

echo ""
echo "=== Done ==="
echo "Status: systemctl status openclaw-watchdog"
echo "Logs:   journalctl -u openclaw-watchdog -f"
echo "Config: $ENV_FILE"
