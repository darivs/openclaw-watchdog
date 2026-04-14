# openclaw-watchdog

Lightweight Python daemon that monitors an OpenClaw Docker container from the host, auto-fixes known issues, applies daily updates, and posts status to Telegram.

**This repo is PUBLIC.** Never commit secrets, credentials, IPs, server-specific paths, or personal configuration. All instance-specific values belong in `.env` (gitignored).

## Architecture

Runs as a **systemd service on the host** (outside the container). This is intentional — it must be able to act even when the OpenClaw container is broken.

Single file: `watchdog.py`, no pip dependencies (stdlib only).

## File Structure

```
watchdog.py          # Main daemon — all logic in one file
test_watchdog.py     # Unit tests (unittest + mock)
install.sh           # Systemd service installer
.env.example         # Template for env vars (never commit real values)
CLAUDE.md            # This file — instructions for AI coding agents
README.md            # Project documentation
```

## Key Functionality

1. **Health Check** (every 2 min): Detects restart loops, exited containers, unhealthy status. Auto-fixes known config issues.
2. **Daily Update** (04:00): `git fetch` → `git pull` → `docker build` → `docker compose up -d` → LLM changelog summary.
3. **Telegram Topic Routing**: Different message types go to different Telegram topics:
   - `maintenance` (env: `TELEGRAM_TOPIC_MAINTENANCE`) — health alerts, restart notifications, auto-fixes
   - `updates` (env: `TELEGRAM_TOPIC_UPDATES`) — update notifications, changelogs
   - `watchdog` (env: `TELEGRAM_TOPIC_WATCHDOG`) — daemon start/stop
4. **CLI**: `--test-topics` (test all topic routing), `--update-now` (manual update cycle)

## Development Rules

- **PUBLIC REPO** — every commit is visible to the world. No secrets, no IPs, no personal data, no instance-specific config. Ever.
- **TDD** — write tests first, then implement. All new features must have tests.
- **Test before deploy** — always run `python3 -m unittest test_watchdog -v`
- **No pip dependencies** — stdlib only (json, logging, os, subprocess, urllib, etc.)
- **Python 3.9+ compatible** — use `from __future__ import annotations` for type hints
- **Single file** — keep all logic in `watchdog.py`, don't split into modules
- **Config via env vars** — all tunable values read from environment, with sensible defaults in code

## Running Tests

```bash
python3 -m unittest test_watchdog -v
```

Tests mock all external calls (Telegram API, Docker, filesystem). The module uses `_setup_logging()` called from `main()` to avoid side effects at import time — this makes it importable in tests.

## Deploy

After testing locally, the instance operator copies `watchdog.py` to the server and restarts the systemd service. See `install.sh` for initial setup.

## What Goes Where

| Belongs in repo | Belongs in `.env` (server only) |
|---|---|
| Logic, constants, defaults | Telegram tokens, chat IDs, topic IDs |
| Tests, documentation | Ollama container name/model |
| `.env.example` (template) | Server-specific paths (if overridden) |
