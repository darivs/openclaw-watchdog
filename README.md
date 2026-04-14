# OpenClaw Watchdog

Lightweight systemd daemon that monitors an [OpenClaw](https://github.com/openclaw/openclaw) container, auto-fixes known issues, applies updates, and posts status to Telegram.

Runs **outside** the container on the Docker host — so it can still act when the container itself is broken.

> **AI agents:** See [CLAUDE.md](CLAUDE.md) for development rules and coding guidelines.

## Features

- **Health monitoring** (every 2 min) — detects restart loops, exited/created containers, unhealthy state
- **Auto-fix** — analyzes container logs and applies known fixes (e.g. removes unrecognized config keys)
- **Auto-restart** — starts stopped containers via `docker compose up -d`
- **Daily updates** (04:00) — `git fetch` → `git pull` → `docker build` → `docker compose up -d`
- **LLM changelog summaries** — uses Ollama to generate human-readable release notes
- **Telegram topic routing** — routes different message types to separate Telegram topics:
  - **maintenance** — health alerts, restart notifications, auto-fixes
  - **updates** — update notifications, changelogs
  - **watchdog** — daemon start/stop messages
- **Fallback** — if LLM is unavailable, posts raw commit changelogs; if topic-specific IDs aren't set, falls back to a default topic

## Requirements

- Python 3.9+
- Docker + Docker Compose
- An OpenClaw instance running from a git-cloned source repo
- Ollama container (for LLM changelog summaries, optional)
- A Telegram bot token (optional — runs without, just skips notifications)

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

All config is via environment variables in `.env`:

| Variable | Description | Default |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | Telegram Bot API token | (empty — disables notifications) |
| `TELEGRAM_CHAT_ID` | Target chat/group ID | (empty) |
| `TELEGRAM_TOPIC_ID` | Default forum topic ID (fallback) | `0` |
| `TELEGRAM_TOPIC_MAINTENANCE` | Topic for health alerts | falls back to `TELEGRAM_TOPIC_ID` |
| `TELEGRAM_TOPIC_UPDATES` | Topic for update notifications | falls back to `TELEGRAM_TOPIC_ID` |
| `TELEGRAM_TOPIC_WATCHDOG` | Topic for daemon start/stop | falls back to `TELEGRAM_TOPIC_ID` |
| `OLLAMA_CONTAINER` | Ollama Docker container name | `ollama` |
| `OLLAMA_MODEL` | LLM model for changelogs | `kimi-k2.5:cloud` |

Paths and behavior constants (update check hour, health interval, etc.) are configured at the top of `watchdog.py`.

## Usage

```bash
# Service management
sudo systemctl status openclaw-watchdog
sudo systemctl restart openclaw-watchdog
sudo journalctl -u openclaw-watchdog -f

# Test topic routing (sends a test message to each topic)
python3 /opt/openclaw-watchdog/watchdog.py --test-topics

# Trigger an update manually
python3 /opt/openclaw-watchdog/watchdog.py --update-now

# Logs
tail -f /var/log/openclaw-watchdog/watchdog.log
```

## Tests

```bash
python3 -m unittest test_watchdog -v
```

Tests cover topic routing resolution, Telegram message dispatch, fallback behavior, and error handling. All external calls are mocked.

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
│         → topic: maintenance     │
│                                  │
│  daily 04:00:                    │
│    ├─ git fetch                  │
│    ├─ update available?          │
│    │   → pull → build → up -d   │
│    └─ LLM changelog summary     │
│        → topic: updates          │
│                                  │
│  start/stop:                     │
│    └─ → topic: watchdog          │
└──────────────────────────────────┘
```

## License

MIT
