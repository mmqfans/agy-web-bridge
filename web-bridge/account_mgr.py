#!/usr/bin/env python3
"""Family-account pool manager CLI for agy-web-bridge (v2.1 Dual-Engine).

Security invariants:
- Never stores Google passwords, cookies, or OAuth tokens in JSON config.
- Every Chrome profile lives outside the Git repo under ~/.agy-web-bridge/profiles/<id> (0700).
- Chrome CDP always binds strictly to 127.0.0.1 and NEVER passes --remote-allow-origins=*.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from cdp_usage import USAGE_URL, fetch_usage, load_state, update_account_state

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = SCRIPT_DIR / "accounts.local.json"
EXAMPLE_CONFIG_PATH = SCRIPT_DIR / "accounts.example.json"
DEFAULT_STATE_PATH = SCRIPT_DIR / "accounts_state.json"

CHROME_CANDIDATES = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
)


def expand_path(raw: str) -> Path:
    return Path(os.path.expanduser(raw)).resolve()


def find_chrome_binary() -> str:
    env_bin = os.environ.get("AGY_WEB_CHROME_BIN")
    if env_bin and Path(env_bin).exists():
        return env_bin
    for cand in CHROME_CANDIDATES:
        if Path(cand).exists():
            return cand
    found = shutil.which("google-chrome") or shutil.which("chromium")
    if found:
        return found
    raise FileNotFoundError(
        "Google Chrome not found. Install Chrome or set AGY_WEB_CHROME_BIN."
    )


def load_or_init_config(config_path: Path) -> dict[str, Any]:
    if config_path.exists():
        return json.loads(config_path.read_text(encoding="utf-8"))
    if EXAMPLE_CONFIG_PATH.exists():
        data = json.loads(EXAMPLE_CONFIG_PATH.read_text(encoding="utf-8"))
        data["accounts"] = []
        return data
    return {
        "schema_version": 2,
        "default_engine": "auto",
        "switch_threshold_pct": 75,
        "usage_cache_ttl_sec": 120,
        "base_cdp_port": 9222,
        "profile_root": "~/.agy-web-bridge/profiles",
        "tmp_root": "~/.agy-web-bridge/tmp",
        "worktree_root": "~/.agy-web-bridge/worktrees",
        "local_cdp": {
            "max_context_tokens": 500000,
            "allow_compress_in_audit": True,
            "secretlint_fail_closed": True,
            "upload_timeout_sec": 60,
            "response_timeout_sec": 300,
            "extra_ignore_patterns": [".env*", "*.pem", "*.key", "secrets.*", "*.sqlite*"],
        },
        "remote_mcp": {
            "enabled": False,
            "min_gemlatch_version": "0.5.2",
            "gateway_port": 3006,
            "shared_mcp_url_hint": "https://<your-cf-domain>/mcp/<43-char-key>",
        },
        "accounts": [],
    }


def save_config(config_path: Path, data: dict[str, Any]) -> None:
    config_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = config_path.with_name(f".{config_path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink()
        raise
    os.chmod(tmp_path, 0o600)
    os.replace(tmp_path, config_path)


def allocate_next_port(cfg: dict[str, Any]) -> int:
    used = {int(a["cdp_port"]) for a in cfg.get("accounts", []) if "cdp_port" in a}
    port = int(cfg.get("base_cdp_port", 9222))
    while port in used:
        port += 1
    return port


def ensure_secure_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)


def launch_isolated_chrome(profile_dir: Path, cdp_port: int, urls: list[str]) -> subprocess.Popen[Any]:
    ensure_secure_dir(profile_dir)
    chrome = find_chrome_binary()
    # Security invariant: bind strictly to 127.0.0.1, NEVER pass --remote-allow-origins=*
    cmd = [
        chrome,
        "--remote-debugging-address=127.0.0.1",
        f"--remote-debugging-port={cdp_port}",
        f"--user-data-dir={profile_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        *urls,
    ]
    return subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def cmd_add(args: argparse.Namespace) -> int:
    cfg_path = Path(args.config)
    state_path = Path(args.state)
    cfg = load_or_init_config(cfg_path)

    existing = next((a for a in cfg["accounts"] if a["id"] == args.id), None)
    if existing:
        print(f"Account '{args.id}' already exists (port {existing['cdp_port']}). Use 'onboard' or 'check'.")
        return 1

    port = args.port or allocate_next_port(cfg)
    profile_root = expand_path(cfg.get("profile_root", "~/.agy-web-bridge/profiles"))
    ensure_secure_dir(profile_root)
    profile_dir = profile_root / args.id
    ensure_secure_dir(profile_dir)

    priority = max((int(a.get("priority", 0)) for a in cfg["accounts"]), default=0) + 1
    entry = {
        "id": args.id,
        "cdp_port": port,
        "user_data_dir": str(profile_dir),
        "mention": args.mention or ("GemLatchReadOnly" if args.with_mcp else ""),
        "priority": priority,
        "enabled": True,
    }
    cfg["accounts"].append(entry)
    save_config(cfg_path, cfg)

    urls = ["https://gemini.google.com", USAGE_URL]
    if args.with_mcp:
        urls.insert(1, "https://gemini.google.com/devmode")

    print(f"[+] Registered '{args.id}' on 127.0.0.1:{port} (profile: {profile_dir}, chmod 700)")
    if args.no_launch:
        return 0

    launch_isolated_chrome(profile_dir, port, urls)
    print("\n请在弹出的隔离 Chrome 窗口中完成：")
    print(f"  1. 登录家庭号 '{args.id}' 的 Google 账号")
    if args.with_mcp:
        hint = cfg.get("remote_mcp", {}).get("shared_mcp_url_hint", "https://<cf-domain>/mcp/<key>")
        print(f"  2. 在 Developer Mode 页面添加只读 MCP URL ({hint})，名称设为 {entry['mention']}")
    print("  3. 切到 gemini.google.com/usage 标签页确认能正常看到用量百分比")
    input("\n完成后回到终端按 Enter 键进行自动 CDP 体检...")

    snap = fetch_usage(port, timeout_sec=10.0)
    update_account_state(
        state_path,
        args.id,
        {
            "status": snap.status,
            "current_usage_pct": snap.current_usage_pct,
            "current_reset_text": snap.current_reset_text,
            "weekly_limit_pct": snap.weekly_limit_pct,
            "weekly_reset_text": snap.weekly_reset_text,
            "last_checked_ts": snap.checked_ts,
        },
    )
    if snap.ok:
        print(
            f"[OK] {args.id} 登记成功！5h 用量: {snap.current_usage_pct}% ({snap.current_reset_text}), "
            f"周用量: {snap.weekly_limit_pct}% ({snap.weekly_reset_text})"
        )
        return 0
    print(f"[WARN] {args.id} 体检未通过 ({snap.status}): {snap.error}")
    return 2


def cmd_onboard(args: argparse.Namespace) -> int:
    cfg = load_or_init_config(Path(args.config))
    state_path = Path(args.state)
    targets = cfg.get("accounts", []) if args.all else [a for a in cfg.get("accounts", []) if a["id"] == args.id]
    if not targets:
        print("No matching accounts found.")
        return 1

    for acct in targets:
        if not acct.get("enabled", True):
            continue
        port = int(acct["cdp_port"])
        snap = fetch_usage(port, timeout_sec=4.0)
        if snap.ok:
            print(f"[SKIP] {acct['id']} (port {port}) already healthy: 5h={snap.current_usage_pct}%, wk={snap.weekly_limit_pct}%")
            continue
        profile_dir = expand_path(acct["user_data_dir"])
        urls = ["https://gemini.google.com", USAGE_URL]
        if acct.get("mention"):
            urls.insert(1, "https://gemini.google.com/devmode")
        launch_isolated_chrome(profile_dir, port, urls)
        input(f"\n请完成 '{acct['id']}' (port {port}) 登录并确认 /usage 可见后按 Enter...")
        snap = fetch_usage(port, timeout_sec=10.0)
        update_account_state(
            state_path,
            acct["id"],
            {
                "status": snap.status,
                "current_usage_pct": snap.current_usage_pct,
                "current_reset_text": snap.current_reset_text,
                "weekly_limit_pct": snap.weekly_limit_pct,
                "weekly_reset_text": snap.weekly_reset_text,
                "last_checked_ts": snap.checked_ts,
            },
        )
        print(f"  -> {acct['id']}: {snap.status} (5h={snap.current_usage_pct}%, wk={snap.weekly_limit_pct}%)")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    cfg = load_or_init_config(Path(args.config))
    state = load_state(Path(args.state)).get("accounts", {})
    print(f"{'ID':<14} {'PORT':<6} {'ENABLED':<8} {'STATUS':<13} {'5H%':<6} {'WK%':<6} {'RESET'}")
    print("-" * 74)
    for acct in sorted(cfg.get("accounts", []), key=lambda x: x.get("priority", 999)):
        aid = acct["id"]
        st = state.get(aid, {})
        c_pct = "-" if st.get("current_usage_pct") is None else f"{st['current_usage_pct']}%"
        w_pct = "-" if st.get("weekly_limit_pct") is None else f"{st['weekly_limit_pct']}%"
        status = st.get("status", "unknown") if acct.get("enabled", True) else "disabled"
        reset = st.get("current_reset_text", "")
        print(f"{aid:<14} {acct['cdp_port']:<6} {str(acct.get('enabled', True)):<8} {status:<13} {c_pct:<6} {w_pct:<6} {reset}")
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    cfg = load_or_init_config(Path(args.config))
    state_path = Path(args.state)
    targets = [a for a in cfg.get("accounts", []) if not args.id or a["id"] == args.id]
    if not targets:
        print("No matching accounts found.")
        return 1

    all_ok = True
    for acct in targets:
        if not acct.get("enabled", True):
            print(f"[DISABLED] {acct['id']}")
            continue
        snap = fetch_usage(int(acct["cdp_port"]), timeout_sec=8.0)
        update_account_state(
            state_path,
            acct["id"],
            {
                "status": snap.status,
                "current_usage_pct": snap.current_usage_pct,
                "current_reset_text": snap.current_reset_text,
                "weekly_limit_pct": snap.weekly_limit_pct,
                "weekly_reset_text": snap.weekly_reset_text,
                "last_checked_ts": snap.checked_ts,
            },
        )
        if snap.ok:
            print(f"[OK]   {acct['id']} (port {acct['cdp_port']}): 5h={snap.current_usage_pct}%, wk={snap.weekly_limit_pct}%")
        else:
            all_ok = False
            print(f"[FAIL] {acct['id']} (port {acct['cdp_port']}): {snap.status} - {snap.error}")
    return 0 if all_ok else 2


def cmd_toggle(args: argparse.Namespace, enabled: bool) -> int:
    cfg_path = Path(args.config)
    cfg = load_or_init_config(cfg_path)
    acct = next((a for a in cfg.get("accounts", []) if a["id"] == args.id), None)
    if not acct:
        print(f"Account '{args.id}' not found.")
        return 1
    acct["enabled"] = enabled
    save_config(cfg_path, cfg)
    update_account_state(Path(args.state), args.id, {"status": "active" if enabled else "disabled"})
    print(f"[OK] Account '{args.id}' enabled={enabled}")
    return 0


def _validated_purge_dir(raw_user_data_dir: str, profile_root: Path) -> Path:
    raw_path = Path(os.path.expanduser(raw_user_data_dir))
    if raw_path.is_symlink():
        raise ValueError(f"Refusing to purge symlink path: {raw_path}")
    resolved = raw_path.resolve()
    root = profile_root.resolve()
    if resolved == root or not resolved.is_relative_to(root):
        raise ValueError(f"Refusing to purge path outside profile_root ({root}): {resolved}")
    return resolved


def cmd_remove(args: argparse.Namespace) -> int:
    cfg_path = Path(args.config)
    cfg = load_or_init_config(cfg_path)
    acct = next((a for a in cfg.get("accounts", []) if a["id"] == args.id), None)
    if not acct:
        print(f"Account '{args.id}' not found.")
        return 1
    purge_target: Path | None = None
    if args.purge:
        profile_root = expand_path(cfg.get("profile_root", "~/.agy-web-bridge/profiles"))
        try:
            purge_target = _validated_purge_dir(acct["user_data_dir"], profile_root)
        except ValueError as exc:
            print(f"[ERR] {exc}", file=sys.stderr)
            return 1
    cfg["accounts"] = [a for a in cfg["accounts"] if a["id"] != args.id]
    save_config(cfg_path, cfg)
    if purge_target is not None and purge_target.exists():
        shutil.rmtree(purge_target)
        print(f"[PURGED] Removed profile directory: {purge_target}")
    print(f"[OK] Removed account '{args.id}' from pool.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="agy-web-bridge family account manager")
    p.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    p.add_argument("--state", default=str(DEFAULT_STATE_PATH))
    sub = p.add_subparsers(dest="command", required=True)

    p_add = sub.add_parser("add", help="Register and onboard a new family account")
    p_add.add_argument("id", help="Account alias (e.g. family-1)")
    p_add.add_argument("--port", type=int, default=None, help="Explicit loopback CDP port")
    p_add.add_argument("--mention", default="", help="Custom MCP app name (optional, remote-mcp only)")
    p_add.add_argument("--with-mcp", action="store_true", help="Also open /devmode to bind remote-mcp")
    p_add.add_argument("--no-launch", action="store_true", help="Write config only without launching Chrome")

    p_on = sub.add_parser("onboard", help="Launch Chrome to sign in accounts")
    p_on.add_argument("--all", action="store_true")
    p_on.add_argument("--id", default="")

    sub.add_parser("list", help="List all accounts and cached /usage percentages")

    p_chk = sub.add_parser("check", help="Check live CDP connectivity and /usage for accounts")
    p_chk.add_argument("--id", default="")

    p_en = sub.add_parser("enable", help="Enable an account")
    p_en.add_argument("id")

    p_dis = sub.add_parser("disable", help="Disable an account")
    p_dis.add_argument("id")

    p_rm = sub.add_parser("remove", help="Remove an account from pool")
    p_rm.add_argument("id")
    p_rm.add_argument("--purge", action="store_true", help="Also delete its isolated Chrome profile directory")

    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "add":
        return cmd_add(args)
    if args.command == "onboard":
        return cmd_onboard(args)
    if args.command == "list":
        return cmd_list(args)
    if args.command == "check":
        return cmd_check(args)
    if args.command == "enable":
        return cmd_toggle(args, True)
    if args.command == "disable":
        return cmd_toggle(args, False)
    if args.command == "remove":
        return cmd_remove(args)
    return 1


if __name__ == "__main__":
    sys.exit(main())
