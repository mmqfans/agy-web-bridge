"""Gemini Web /usage parser, loopback port probe, and concurrency-safe state store.

- Parses `Current usage` (5-hour rolling %) and `Weekly limit` (%) from /usage text.
- Probes local loopback Chrome port (127.0.0.1:<port>) via TCP socket.
- Delegates live page text retrieval to a configurable local probe command
  (AGY_WEB_USAGE_PROBE_CMD) or injected callable for unit tests.
- Persists accounts_state.json safely using fcntl.flock + atomic os.replace.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import shlex
import socket
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

USAGE_URL = "https://gemini.google.com/usage"

_CURRENT_RE = re.compile(
    r"Current\s+usage[^\d%]{0,40}(\d{1,3})\s*%(?:[^\n]{0,80}?Resets?\s+([^\n]+))?",
    re.IGNORECASE | re.DOTALL,
)
_WEEKLY_RE = re.compile(
    r"Weekly\s+limit[^\d%]{0,40}(\d{1,3})\s*%(?:[^\n]{0,80}?Resets?\s+([^\n]+))?",
    re.IGNORECASE | re.DOTALL,
)
_PCT_FALLBACK_RE = re.compile(r"(\d{1,3})\s*%")


@dataclass
class UsageSnapshot:
    ok: bool
    status: str  # active | auth_expired | offline | error
    current_usage_pct: int | None = None
    current_reset_text: str = ""
    weekly_limit_pct: int | None = None
    weekly_reset_text: str = ""
    checked_ts: float = 0.0
    error: str = ""


def parse_usage_text(page_text: str, checked_ts: float | None = None) -> UsageSnapshot:
    """Parse 5-hour 'Current usage' and 'Weekly limit' percentages from /usage text."""
    ts = checked_ts if checked_ts is not None else time.time()
    text = (page_text or "").strip()
    if not text:
        return UsageSnapshot(ok=False, status="error", checked_ts=ts, error="Empty usage text")

    lower = text.lower()
    if "auth_expired" in lower or ("sign in" in lower and "current usage" not in lower):
        return UsageSnapshot(
            ok=False,
            status="auth_expired",
            checked_ts=ts,
            error="Session requires re-authentication",
        )

    cur_match = _CURRENT_RE.search(text)
    wk_match = _WEEKLY_RE.search(text)

    cur_pct: int | None = int(cur_match.group(1)) if cur_match else None
    cur_reset = (cur_match.group(2) or "").strip() if cur_match else ""
    wk_pct: int | None = int(wk_match.group(1)) if wk_match else None
    wk_reset = (wk_match.group(2) or "").strip() if wk_match else ""

    if cur_pct is None and wk_pct is None and any(tok in lower for tok in ("usage", "limit", "quota")):
        pcts = [int(m.group(1)) for m in _PCT_FALLBACK_RE.finditer(text) if int(m.group(1)) <= 100]
        if len(pcts) >= 2:
            cur_pct, wk_pct = pcts[0], pcts[1]
        elif len(pcts) == 1:
            cur_pct = pcts[0]

    if cur_pct is None and wk_pct is None:
        return UsageSnapshot(
            ok=False,
            status="error",
            checked_ts=ts,
            error="Could not parse usage percentages from /usage text",
        )

    if cur_pct is not None:
        cur_pct = max(0, min(100, cur_pct))
    if wk_pct is not None:
        wk_pct = max(0, min(100, wk_pct))

    return UsageSnapshot(
        ok=True,
        status="active",
        current_usage_pct=cur_pct,
        current_reset_text=cur_reset,
        weekly_limit_pct=wk_pct,
        weekly_reset_text=wk_reset,
        checked_ts=ts,
    )


def probe_cdp_endpoint(cdp_port: int, timeout_sec: float = 3.0) -> bool:
    """Verify local loopback debugging port is accepting TCP connections."""
    try:
        with socket.create_connection(("127.0.0.1", int(cdp_port)), timeout=timeout_sec):
            return True
    except OSError:
        return False


def _default_usage_probe_cmd() -> str:
    default_script = Path(__file__).resolve().parent / "drivers" / "gemini_mcp_usage.mjs"
    if default_script.exists():
        return f"node {default_script}"
    return ""


def _run_usage_probe_command(cdp_port: int, timeout_sec: float = 10.0) -> tuple[str, str]:
    """Run external usage probe command configured via AGY_WEB_USAGE_PROBE_CMD or built-in adapter."""
    raw_cmd = os.environ.get("AGY_WEB_USAGE_PROBE_CMD", "").strip() or _default_usage_probe_cmd()
    if not raw_cmd:
        raise RuntimeError(
            "AGY_WEB_USAGE_PROBE_CMD is not configured. Set it to a local usage probe command "
            "to enable live /usage reads."
        )
    cmd = [*shlex.split(raw_cmd), "--port", str(cdp_port), "--url", USAGE_URL]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_sec, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"Usage probe failed (rc={proc.returncode}): {proc.stderr.strip()[:300]}")
    out = proc.stdout.strip()
    if out.startswith("{"):
        try:
            payload = json.loads(out)
            return str(payload.get("url", USAGE_URL)), str(payload.get("text", ""))
        except json.JSONDecodeError:
            pass
    return USAGE_URL, out


def fetch_usage(
    cdp_port: int,
    timeout_sec: float = 10.0,
    *,
    probe_fn: Callable[[int, float], tuple[str, str]] | None = None,
) -> UsageSnapshot:
    """Fetch live /usage percentages from a local loopback browser instance."""
    now = time.time()
    if probe_fn is None and not probe_cdp_endpoint(cdp_port, timeout_sec=min(timeout_sec, 3.0)):
        return UsageSnapshot(
            ok=False,
            status="offline",
            checked_ts=now,
            error=f"Chrome debugging endpoint not listening on 127.0.0.1:{cdp_port}",
        )

    runner = probe_fn or _run_usage_probe_command
    try:
        final_url, body_text = runner(cdp_port, timeout_sec)
    except Exception as exc:
        return UsageSnapshot(
            ok=False,
            status="error",
            checked_ts=now,
            error=f"Usage fetch failed: {exc}",
        )

    if final_url and "gemini.google.com" not in final_url.lower():
        return UsageSnapshot(
            ok=False,
            status="auth_expired",
            checked_ts=now,
            error=f"Redirected outside Gemini Web ({final_url}); sign-in required",
        )

    return parse_usage_text(body_text, checked_ts=now)


def _lock_path_for(state_path: Path) -> Path:
    return state_path.with_name(f".{state_path.name}.lock")


def load_state(state_path: Path) -> dict[str, Any]:
    """Read accounts_state.json safely under a shared flock."""
    if not state_path.exists():
        return {"schema_version": 2, "accounts": {}}
    lock_path = _lock_path_for(state_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_SH)
        try:
            if not state_path.exists():
                return {"schema_version": 2, "accounts": {}}
            return json.loads(state_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {"schema_version": 2, "accounts": {}}
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def update_account_state(
    state_path: Path, account_id: str, fields: dict[str, Any]
) -> dict[str, Any]:
    """Atomically merge fields for an account in accounts_state.json using exclusive flock + os.replace."""
    state_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = _lock_path_for(state_path)
    with open(lock_path, "a+", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            if state_path.exists():
                try:
                    data = json.loads(state_path.read_text(encoding="utf-8"))
                except json.JSONDecodeError:
                    data = {"schema_version": 2, "accounts": {}}
            else:
                data = {"schema_version": 2, "accounts": {}}

            accounts = data.setdefault("accounts", {})
            entry = accounts.setdefault(account_id, {})
            entry.update(fields)
            entry["updated_ts"] = time.time()

            tmp_path = state_path.with_name(f".{state_path.name}.{os.getpid()}.{time.time_ns()}.tmp")
            fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
            except Exception:
                if tmp_path.exists():
                    tmp_path.unlink()
                raise
            os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, state_path)
            return data
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def invalidate_usage_cache(state_path: Path, account_id: str, cooldown_sec: int = 300) -> dict[str, Any]:
    """Immediately invalidate cached usage TTL (e.g. on RATE_LIMITED) and record cooldown."""
    now = time.time()
    return update_account_state(
        state_path,
        account_id,
        {
            "last_checked_ts": 0.0,
            "status": "cooldown",
            "cooldown_until_ts": now + cooldown_sec,
        },
    )
