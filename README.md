# OpenClaw Watchdog

Lightweight systemd daemon that monitors an [OpenClaw](https://github.com/openclaw/openclaw) container, auto-fixes known issues, applies updates, and posts status to a Telegram maintenance channel.

Runs **outside** the container on the Docker host — so it can still act when the container itself is broken.

## Features

- **Health monitoring** (every 2 min) — detects restart loops, exited/created containers, unhealthy state
- **Auto-fix** — analyzes container logs and applies known fixes (e.g. removes unrecognized config keys)
- **Auto-restart** — starts stopped containers via `docker compose up -d`
- **Daily updates** (04:00) — `git fetch` → `git pull` → `docker build` → `docker compose up -d`
- **LLM changelog summaries** — uses Ollama (Kimi K2.5) to generate human-readable release notes
- **Telegram notifications** — posts all events to a configurable Telegram topic
- **Fallback** — if LLM is unavailable, posts raw commit changelogs instead

## Requirements

- Python 3.10+
- Docker + Docker Compose
- An OpenClaw instance running from a git-cloned source repo
- Ollama container (for LLM changelog summaries, optional)
- A Telegram bot token

## Install

```bash
# Clone
git clone https://github.com/darivs/openclaw-watchdog.git
cd openclaw-watchdog

# Configure
cp .env.example /opt/openclaw-watchdog/.env
nano /opt/openclaw-watchdog/.env  # fill in your values

# Install as systemd service
sudo bash install.sh
```

## Configuration

All config is via environment variables in `/opt/openclaw-watchdog/.env`:

| Variable | Description |
|---|---|
| `TELEGRAM_BOT_TOKEN` | Telegram Bot API token |
| `TELEGRAM_CHAT_ID` | Target chat/group ID |
| `TELEGRAM_TOPIC_ID` | Forum topic/thread ID for messages |
| `OLLAMA_CONTAINER` | Ollama Docker container name (default: `ollama`) |
| `OLLAMA_MODEL` | LLM model for changelog summaries (default: `kimi-k2.5:cloud`) |

Paths and behavior constants (update check hour, health interval, etc.) are configured at the top of `watchdog.py`.

## Usage

```bash
# Service management
sudo systemctl status openclaw-watchdog
sudo systemctl restart openclaw-watchdog
sudo journalctl -u openclaw-watchdog -f

# Trigger an update manually (outside the daemon)
sudo bash -c 'source /opt/openclaw-watchdog/.env && export TELEGRAM_BOT_TOKEN TELEGRAM_CHAT_ID TELEGRAM_TOPIC_ID && python3 /opt/openclaw-watchdog/watchdog.py --update-now'

# Logs
tail -f /var/log/openclaw-watchdog/watchdog.log
```

## How it works

```
┌──────────────────────────────────┐
│         Main Loop                │
│                                  │
│  every 2 min:                    │
│    ├─ restart loop? → diagnose   │
│    │   → auto-fix → restart      │
│    ├─ exited/created? → start    │
│    └─ unhealthy? → notify        │
│                                  │
│  daily 04:00:                    │
│    ├─ git fetch                  │
│    ├─ update available?          │
│    │   → pull → build → up -d   │
│    └─ LLM changelog summary     │
│        → Telegram                │
└──────────────────────────────────┘
```

## License

MIT
