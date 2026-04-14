#!/usr/bin/env python3
"""
OpenClaw Watchdog — Lightweight daemon that monitors the OpenClaw container,
auto-fixes known issues, applies updates, and posts status to Telegram.

Runs as a systemd service on the host (outside the container).
"""
from __future__ import annotations

import json
import logging
import os
import re
import signal
import subprocess
import sys
import time
import urllib.request
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

# ── Configuration ────────────────────────────────────────────────

OPENCLAW_SRC = Path("/home/openclaw/openclaw-src")
OPENCLAW_CONFIG = Path("/home/openclaw/.openclaw/openclaw.json")
COMPOSE_PROJECT = "openclaw-src"
CONTAINER_NAME = "openclaw-src-openclaw-gateway-1"

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
TELEGRAM_TOPIC_ID = int(os.environ.get("TELEGRAM_TOPIC_ID", "0"))

# Topic routing: different message types go to different Telegram topics
def _topic_id(env_key: str) -> int:
    """Resolve a topic ID from env, falling back to TELEGRAM_TOPIC_ID."""
    val = os.environ.get(env_key, "").strip()
    return int(val) if val else 0

TELEGRAM_TOPICS = {
    "maintenance": _topic_id("TELEGRAM_TOPIC_MAINTENANCE") or TELEGRAM_TOPIC_ID,
    "updates":     _topic_id("TELEGRAM_TOPIC_UPDATES") or TELEGRAM_TOPIC_ID,
    "watchdog":    _topic_id("TELEGRAM_TOPIC_WATCHDOG") or TELEGRAM_TOPIC_ID,
}

OLLAMA_CONTAINER = os.environ.get("OLLAMA_CONTAINER", "ollama")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "kimi-k2.5:cloud")

HEALTH_CHECK_INTERVAL = 120        # seconds (2 min)
UPDATE_CHECK_HOUR = 4              # 04:00 local time
MAX_RESTART_COUNT = 3              # restarts within window = loop
RESTART_WINDOW = 300               # 5 min window for loop detection
COOLDOWN_AFTER_FIX = 300           # wait 5 min after a fix before next check
LOG_TAIL_LINES = 50

LOG_DIR = Path("/var/log/openclaw-watchdog")

def _setup_logging():
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=[
            logging.FileHandler(LOG_DIR / "watchdog.log"),
            logging.StreamHandler(sys.stdout),
        ],
    )

log = logging.getLogger("watchdog")

# ── Telegram ─────────────────────────────────────────────────────

def tg_send(text: str, topic: str = "maintenance", parse_mode: str = "Markdown") -> bool:
    """Send a message to a Telegram topic. topic: 'maintenance', 'updates', or 'watchdog'."""
    if not TELEGRAM_BOT_TOKEN:
        log.warning("No TELEGRAM_BOT_TOKEN set, skipping notification")
        return False
    topic_id = TELEGRAM_TOPICS.get(topic, TELEGRAM_TOPICS["maintenance"])
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = json.dumps({
        "chat_id": TELEGRAM_CHAT_ID,
        "message_thread_id": topic_id,
        "text": text,
        "parse_mode": parse_mode,
    }).encode()
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status == 200
    except Exception as e:
        log.error(f"Telegram send failed: {e}")
        return False

# ── LLM (Ollama) ────────────────────────────────────────────────

def get_ollama_ip() -> str | None:
    """Resolve Ollama container IP via docker inspect."""
    result = subprocess.run(
        ["docker", "inspect", OLLAMA_CONTAINER, "--format", "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}"],
        capture_output=True, text=True, timeout=10,
    )
    if result.returncode != 0:
        return None
    ips = result.stdout.strip().split()
    return ips[0] if ips else None

def _llm_call(ip: str, model: str, messages: list, max_tokens: int) -> str | None:
    """Blocking LLM call — run inside a thread for timeout safety."""
    url = f"http://{ip}:11434/v1/chat/completions"
    payload = json.dumps({
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": 0.3,
    }).encode()
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as resp:
        data = json.loads(resp.read())
        msg = data["choices"][0]["message"]
        content = msg.get("content", "").strip()
        if content:
            return content
        reasoning = msg.get("reasoning", "").strip()
        if reasoning:
            log.warning("LLM returned reasoning but no content, using reasoning output")
            return reasoning
        return None

def llm_summarize(prompt: str, max_tokens: int = 8192, hard_timeout: int = 180) -> str | None:
    """Call Ollama chat completion API with a hard thread-based timeout."""
    import threading

    ip = get_ollama_ip()
    if not ip:
        log.error("Cannot resolve Ollama container IP")
        return None

    messages = [
        {"role": "system", "content": "Du bist ein technischer Release-Notes-Schreiber. Fasse Git-Changelogs kurz und verständlich auf Deutsch zusammen. Gruppiere nach Kategorie (Fixes, Features, Sonstiges). Nutze Telegram Markdown-Formatierung (*bold*, `code`). Maximal 15 Zeilen. Antworte direkt mit der Zusammenfassung, ohne Erklärung."},
        {"role": "user", "content": prompt},
    ]

    result = [None]
    error = [None]

    def worker():
        try:
            result[0] = _llm_call(ip, OLLAMA_MODEL, messages, max_tokens)
        except Exception as e:
            error[0] = e

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    thread.join(timeout=hard_timeout)

    if thread.is_alive():
        log.error(f"LLM call timed out after {hard_timeout}s — aborting")
        return None
    if error[0]:
        log.error(f"LLM summarize failed: {error[0]}")
        return None
    return result[0]

# ── Shell helpers ────────────────────────────────────────────────

def run(cmd: str | list, timeout: int = 120, cwd: str | Path | None = None, user: str | None = None) -> tuple[int, str]:
    """Run a shell command and return (exit_code, combined_output)."""
    if user:
        if isinstance(cmd, list):
            cmd = " ".join(cmd)
        cmd = ["sudo", "-u", user, "bash", "-c", cmd]
    elif isinstance(cmd, str):
        cmd = ["bash", "-c", cmd]
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout, cwd=cwd,
        )
        return result.returncode, (result.stdout + result.stderr).strip()
    except subprocess.TimeoutExpired:
        return 1, "Command timed out"
    except Exception as e:
        return 1, str(e)

# ── Container status ─────────────────────────────────────────────

def get_container_status() -> dict:
    """Get container status via docker inspect."""
    rc, out = run(f"docker inspect {CONTAINER_NAME} --format '{{{{json .State}}}}'")
    if rc != 0:
        return {"Status": "not_found", "Running": False}
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        return {"Status": "unknown", "Running": False}

def get_container_restart_count() -> int:
    """Get the container's restart count."""
    state = get_container_status()
    return state.get("RestartCount", 0)

def is_restart_loop() -> bool:
    """Check if container is in a restart loop."""
    state = get_container_status()
    status = state.get("Status", "")
    if status == "restarting":
        return True
    # Also detect rapid restarts
    restart_count = state.get("RestartCount", 0)
    if restart_count >= MAX_RESTART_COUNT:
        # Check if it's recent by looking at the last started time
        started = state.get("StartedAt", "")
        if started:
            try:
                start_time = datetime.fromisoformat(started.replace("Z", "+00:00"))
                age = (datetime.now(timezone.utc) - start_time).total_seconds()
                if age < RESTART_WINDOW:
                    return True
            except (ValueError, TypeError):
                pass
    return False

def is_healthy() -> bool:
    """Check if container is running and healthy."""
    state = get_container_status()
    if not state.get("Running", False):
        return False
    health = state.get("Health", {})
    health_status = health.get("Status", "none")
    # If no healthcheck is configured, just check Running
    if health_status == "none":
        return True
    return health_status == "healthy"

# ── Log analysis & auto-fix ──────────────────────────────────────

def get_recent_logs(lines: int = LOG_TAIL_LINES) -> str:
    """Get recent container logs."""
    rc, out = run(f"docker logs {CONTAINER_NAME} --tail {lines} 2>&1")
    return out if rc == 0 else ""

def diagnose_and_fix() -> tuple[bool, str]:
    """
    Analyze logs, attempt known fixes.
    Returns (fixed: bool, description: str).
    """
    logs = get_recent_logs()

    # Fix 1: Unrecognized config keys
    match = re.search(r"Unrecognized keys?:\s*(.+)", logs)
    if match:
        bad_keys_str = match.group(1).strip().strip('"').strip("'")
        return fix_unrecognized_config_keys(logs)

    # Fix 2: Config invalid (generic)
    if "Config invalid" in logs:
        return False, "Config invalid (unknown cause — needs manual review)"

    # Fix 3: Port already in use
    if "EADDRINUSE" in logs:
        return False, "Port already in use — another instance may be running"

    return False, "Unknown issue — logs need manual review"

def fix_unrecognized_config_keys(logs: str) -> tuple[bool, str]:
    """Remove unrecognized keys from openclaw config."""
    try:
        config_text = OPENCLAW_CONFIG.read_text()
        config = json.loads(config_text)
    except (PermissionError, FileNotFoundError, json.JSONDecodeError) as e:
        return False, f"Cannot read config: {e}"

    # Parse all "section: Unrecognized keys: key1, key2" patterns
    fixes = []
    for m in re.finditer(r'(\w[\w.]*?):\s*Unrecognized keys?:\s*"([^"]+)"', logs):
        section_path = m.group(1).strip()
        bad_keys = [k.strip().strip('"').strip("'") for k in m.group(2).split(",")]

        # Navigate to the section
        obj = config
        for part in section_path.split("."):
            if isinstance(obj, dict) and part in obj:
                obj = obj[part]
            else:
                obj = None
                break

        if obj is not None and isinstance(obj, dict):
            for key in bad_keys:
                if key in obj:
                    del obj[key]
                    fixes.append(f"`{section_path}.{key}`")

    if not fixes:
        return False, "Found 'Unrecognized keys' error but couldn't parse which keys to remove"

    # Write fixed config (as openclaw user)
    try:
        tmp = Path("/tmp/openclaw-watchdog-config.json")
        tmp.write_text(json.dumps(config, indent=2, ensure_ascii=False))
        rc, out = run(f"cp {tmp} {OPENCLAW_CONFIG} && chown openclaw:openclaw {OPENCLAW_CONFIG} && chmod 600 {OPENCLAW_CONFIG}")
        tmp.unlink(missing_ok=True)
        if rc != 0:
            return False, f"Failed to write fixed config: {out}"
    except Exception as e:
        return False, f"Failed to write config: {e}"

    desc = f"Removed unrecognized config keys: {', '.join(fixes)}"
    return True, desc

def restart_openclaw() -> tuple[bool, str]:
    """Restart the OpenClaw container (uses 'up -d' to also handle created/stopped state)."""
    rc, out = run(
        f"cd {OPENCLAW_SRC} && docker compose up -d",
        timeout=120,
        user="openclaw",
    )
    if rc == 0:
        return True, "Container started"
    return False, f"Start failed: {out}"

# ── Update logic ─────────────────────────────────────────────────

def check_for_updates() -> tuple[bool, str, str]:
    """
    Check if there's a newer version available.
    Returns (has_update, current_version, latest_version).
    """
    rc, out = run(f"cd {OPENCLAW_SRC} && git fetch origin main --tags 2>&1", user="openclaw")
    if rc != 0:
        log.error(f"git fetch failed: {out}")
        return False, "unknown", "unknown"

    # Current HEAD
    rc, current = run(f"cd {OPENCLAW_SRC} && git rev-parse HEAD", user="openclaw")
    current = current.strip()

    # Latest on origin/main
    rc, latest = run(f"cd {OPENCLAW_SRC} && git rev-parse origin/main", user="openclaw")
    latest = latest.strip()

    # Get readable version descriptions
    rc, current_desc = run(f"cd {OPENCLAW_SRC} && git describe --tags --always HEAD", user="openclaw")
    rc, latest_desc = run(f"cd {OPENCLAW_SRC} && git describe --tags --always origin/main", user="openclaw")

    has_update = current != latest
    return has_update, current_desc.strip(), latest_desc.strip()

def get_version_changelogs(from_ref: str, to_ref: str = "origin/main") -> list[str]:
    """
    Get changelogs for all version tags between from_ref and to_ref.
    Returns a list of formatted changelog strings (one per tag).
    """
    # Find all version tags between the two refs
    rc, tag_list = run(
        f"cd {OPENCLAW_SRC} && git tag --sort=version:refname --merged {to_ref} | grep '^v'",
        user="openclaw",
    )
    if rc != 0 or not tag_list.strip():
        return []

    all_tags = [t.strip() for t in tag_list.strip().split("\n") if t.strip()]

    # Filter to tags that are AFTER from_ref
    relevant_tags = []
    for tag in all_tags:
        rc, is_ancestor = run(
            f"cd {OPENCLAW_SRC} && git merge-base --is-ancestor {from_ref} {tag}",
            user="openclaw",
        )
        if rc == 0:
            # tag is a descendant of from_ref (i.e. newer)
            # but skip if it IS from_ref
            rc2, tag_hash = run(f"cd {OPENCLAW_SRC} && git rev-parse {tag}^{{}}", user="openclaw")
            rc3, from_hash = run(f"cd {OPENCLAW_SRC} && git rev-parse {from_ref}", user="openclaw")
            if tag_hash.strip() != from_hash.strip():
                relevant_tags.append(tag)

    if not relevant_tags:
        # No version tags in between — just show the commit log
        rc, commits = run(
            f"cd {OPENCLAW_SRC} && git log --oneline {from_ref}..{to_ref} | head -30",
            user="openclaw",
        )
        if rc == 0 and commits.strip():
            return [f"*Commits seit letztem Update:*\n```\n{commits.strip()}\n```"]
        return []

    changelogs = []
    for tag in relevant_tags:
        # Get tag annotation (if annotated tag), strip SSH signatures
        rc, tag_msg = run(
            f"cd {OPENCLAW_SRC} && git tag -l --format='%(contents)' {tag}",
            user="openclaw",
        )
        tag_message = ""
        if rc == 0 and tag_msg.strip():
            # Remove SSH signature blocks and keep only meaningful text
            cleaned = re.sub(r"-----BEGIN SSH SIGNATURE-----.*?-----END SSH SIGNATURE-----", "", tag_msg, flags=re.DOTALL).strip()
            # Remove lines that are just the version string repeated
            lines = [l for l in cleaned.split("\n") if l.strip() and l.strip() not in (tag, tag.lstrip("v"), f"openclaw {tag.lstrip('v')}")]
            tag_message = "\n".join(lines).strip()

        # Get commits in this tag (from previous tag or from_ref)
        idx = relevant_tags.index(tag)
        prev = relevant_tags[idx - 1] if idx > 0 else from_ref
        rc, commits = run(
            f"cd {OPENCLAW_SRC} && git log --oneline {prev}..{tag} | head -20",
            user="openclaw",
        )
        commit_list = commits.strip() if rc == 0 else ""

        entry = f"*{tag}*"
        if tag_message:
            entry += f"\n{tag_message}"
        if commit_list:
            entry += f"\n```\n{commit_list}\n```"
        changelogs.append(entry)

    return changelogs

def apply_update() -> tuple[bool, str, str]:
    """
    Pull latest changes, rebuild image, and restart.
    Returns (success, description, old_head_ref).
    """
    steps = []

    # Save current HEAD before pulling
    rc, old_head = run(f"cd {OPENCLAW_SRC} && git rev-parse HEAD", user="openclaw")
    old_head = old_head.strip()

    # 1. Git pull
    rc, out = run(f"cd {OPENCLAW_SRC} && git pull origin main", timeout=120, user="openclaw")
    if rc != 0:
        return False, f"git pull failed: {out}", old_head
    steps.append("git pull: OK")

    # 2. Docker build
    log.info("Building new image (this may take a while)...")
    rc, out = run(
        f"cd {OPENCLAW_SRC} && docker build -t openclaw:local .",
        timeout=1200,
        user="openclaw",
    )
    if rc != 0:
        return False, f"docker build failed (last 500 chars): ...{out[-500:]}", old_head
    steps.append("docker build: OK")

    # 3. Restart
    rc, out = run(f"cd {OPENCLAW_SRC} && docker compose up -d", timeout=120, user="openclaw")
    if rc != 0:
        return False, f"docker compose up failed: {out}", old_head
    steps.append("docker compose up: OK")

    return True, "\n".join(steps), old_head

# ── Main loop ────────────────────────────────────────────────────

_running = True

def _shutdown(signum, frame):
    global _running
    log.info(f"Received signal {signum}, shutting down...")
    _running = False

def run_update_cycle():
    """Run a full update check + apply + changelog cycle. Used by main loop and --update-now."""
    log.info("Running update check...")
    has_update, current_ver, latest_ver = check_for_updates()
    if not has_update:
        log.info(f"No update available (current: {current_ver})")
        return False

    log.info(f"Update available: {current_ver} -> {latest_ver}")
    tg_send(f"🔄 *Update verfügbar*\n`{current_ver}` → `{latest_ver}`\n\nStarte Update...", topic="updates")

    ok, desc, old_head = apply_update()
    if ok:
        # Wait for container to be healthy
        time.sleep(30)
        healthy = is_healthy()
        status_emoji = "✅" if healthy else "⚠️"
        tg_send(
            f"{status_emoji} *Update abgeschlossen*\n"
            f"`{current_ver}` → `{latest_ver}`\n\n"
            f"Container: {'healthy' if healthy else 'starting/unhealthy'}\n"
            f"```\n{desc}\n```",
            topic="updates",
        )

        # Post LLM-summarized changelog
        changelogs = get_version_changelogs(old_head)
        if changelogs:
            raw_changelog = "\n\n".join(changelogs)
            # Truncate if too long for LLM context
            if len(raw_changelog) > 12000:
                raw_changelog = raw_changelog[:12000] + "\n…(gekürzt)"

            log.info("Asking LLM to summarize changelog...")
            summary = llm_summarize(
                f"Fasse folgende OpenClaw Release-Änderungen zusammen "
                f"(Update von `{current_ver}` auf `{latest_ver}`):\n\n{raw_changelog}"
            )
            if summary:
                header = f"📋 *Changelog* (`{current_ver}` → `{latest_ver}`)\n\n"
                msg = header + summary
                if len(msg) > 4000:
                    msg = msg[:3990] + "\n…"
                tg_send(msg, topic="updates")
            else:
                # Fallback: post raw changelogs if LLM fails
                log.warning("LLM summary failed, posting raw changelogs")
                tg_send(f"📋 *Changelog* (`{current_ver}` → `{latest_ver}`):", topic="updates")
                for entry in changelogs:
                    if len(entry) > 4000:
                        entry = entry[:3990] + "\n…"
                    tg_send(entry, topic="updates")
                    time.sleep(0.5)
        else:
            log.info("No version tags found between old and new HEAD")
    else:
        tg_send(f"❌ *Update fehlgeschlagen*\n`{current_ver}` → `{latest_ver}`\n\n{desc}", topic="updates")

    return True

def main():
    global _running
    _setup_logging()
    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    # ── CLI: --test-topics ──
    if "--test-topics" in sys.argv:
        log.info("Testing topic routing...")
        for topic in ("watchdog", "maintenance", "updates"):
            tid = TELEGRAM_TOPICS.get(topic, 0)
            ok = tg_send(f"🧪 *Topic-Test:* `{topic}` (ID: {tid})", topic=topic)
            log.info(f"  {topic} (topic_id={tid}): {'✓' if ok else '✗'}")
        return

    # ── CLI: --update-now ──
    if "--update-now" in sys.argv:
        log.info("Manual update triggered via --update-now")
        try:
            run_update_cycle()
        except Exception as e:
            log.exception(f"Update error: {e}")
            tg_send(f"❌ *Update-Check Fehler*\n`{e}`", topic="updates")
        return

    if not TELEGRAM_BOT_TOKEN:
        log.warning("TELEGRAM_BOT_TOKEN not set — notifications disabled")

    log.info("OpenClaw Watchdog started")
    tg_send("🔧 *OpenClaw Watchdog* gestartet\nHealth-Check alle 2 Min, Update-Check täglich 04:00", topic="watchdog")

    last_update_check_date = None
    cooldown_until = 0

    while _running:
        now = datetime.now()

        # ── Health check ──
        if time.time() > cooldown_until:
            try:
                if is_restart_loop():
                    log.warning("Restart loop detected!")
                    tg_send("⚠️ *Restart-Loop erkannt*\nAnalysiere Logs...")

                    fixed, desc = diagnose_and_fix()
                    if fixed:
                        log.info(f"Auto-fix applied: {desc}")
                        ok, restart_msg = restart_openclaw()
                        if ok:
                            tg_send(f"✅ *Auto-Fix angewandt*\n{desc}\n\nContainer neu gestartet")
                        else:
                            tg_send(f"⚠️ *Fix angewandt, Restart fehlgeschlagen*\n{desc}\n{restart_msg}")
                        cooldown_until = time.time() + COOLDOWN_AFTER_FIX
                    else:
                        tg_send(f"❌ *Restart-Loop — manueller Eingriff nötig*\n{desc}")
                        cooldown_until = time.time() + COOLDOWN_AFTER_FIX

                elif not is_healthy():
                    state = get_container_status()
                    status = state.get("Status", "unknown")
                    health = state.get("Health", {}).get("Status", "none")
                    if status == "not_found":
                        log.warning("Container not found")
                        tg_send("❌ *OpenClaw Container nicht gefunden*\nManueller Start nötig")
                        cooldown_until = time.time() + COOLDOWN_AFTER_FIX
                    elif status in ("exited", "created"):
                        log.warning(f"Container {status}, attempting start...")
                        ok, msg = restart_openclaw()
                        if ok:
                            tg_send("🔁 *Container war gestoppt* — neu gestartet")
                        else:
                            tg_send(f"❌ *Container gestoppt, Restart fehlgeschlagen*\n{msg}")
                        cooldown_until = time.time() + COOLDOWN_AFTER_FIX
                    elif health == "unhealthy":
                        log.warning("Container unhealthy")
                        logs_snippet = get_recent_logs(20)
                        last_lines = "\n".join(logs_snippet.split("\n")[-5:])
                        tg_send(f"⚠️ *Container unhealthy*\nLetzte Logs:\n```\n{last_lines}\n```")
                        cooldown_until = time.time() + COOLDOWN_AFTER_FIX
            except Exception as e:
                log.exception(f"Health check error: {e}")

        # ── Daily update check ──
        if now.hour == UPDATE_CHECK_HOUR and last_update_check_date != now.date():
            last_update_check_date = now.date()
            try:
                run_update_cycle()
            except Exception as e:
                log.exception(f"Update check error: {e}")
                tg_send(f"❌ *Update-Check Fehler*\n`{e}`", topic="updates")

        # Sleep in small increments for responsive shutdown
        for _ in range(HEALTH_CHECK_INTERVAL):
            if not _running:
                break
            time.sleep(1)

    log.info("Watchdog stopped")
    tg_send("🛑 *OpenClaw Watchdog* gestoppt", topic="watchdog")

if __name__ == "__main__":
    main()
