#!/usr/bin/env python3
"""agy-web-bridge local autonomous dev/audit/fix-cua orchestration loop (v2.1).

Core responsibilities:
- AccountPoolManager: 75% dual-threshold (5h Current usage OR Weekly limit) auto-rotation,
  120s cache TTL, immediate invalidation on RATE_LIMITED, auth_expired exclusion, and
  structured handoff.md (<= 2 KiB) generation on account switch.
- Git checkpoint + 3-tier `git apply` tolerance (`--check` -> `--recount --ignore-whitespace`
  -> `--3way`), rolling back immediately to checkpoint on `--3way` conflict before format retry.
- Process-group isolated test runner (`start_new_session=True`, 180s timeout, `os.killpg` cleanup)
  with head-20 / tail-60 error truncation.
- Exit codes: 0=PASS, 1=FATAL/SECRETLINT_BLOCKED, 2=MAX_ROUNDS_EXHAUSTED,
  3=POOL_EXHAUSTED, 4=AUDIT_P0_BLOCKED, 5=CONTEXT_TOO_LARGE, 6=NEEDS_HUMAN.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from cdp_usage import (
    UsageSnapshot,
    fetch_usage,
    invalidate_usage_cache,
    load_state,
    update_account_state,
)
from engines import EngineResult, ErrorCode, LocalCDPEngine, RemoteMCPEngine, WebDispatchEngine

SCRIPT_DIR = Path(__file__).resolve().parent
PROMPTS_DIR = SCRIPT_DIR / "prompts"
DEFAULT_CONFIG_PATH = SCRIPT_DIR / "accounts.local.json"
DEFAULT_STATE_PATH = SCRIPT_DIR / "accounts_state.json"

EXIT_OK = 0
EXIT_FATAL = 1
EXIT_MAX_ROUNDS = 2
EXIT_POOL_EXHAUSTED = 3
EXIT_AUDIT_P0_BLOCKED = 4
EXIT_CONTEXT_TOO_LARGE = 5
EXIT_NEEDS_HUMAN = 6


def truncate_error_log(text: str, head_lines: int = 20, tail_lines: int = 60) -> str:
    """Keep head 20 + tail 60 lines of test failure output to protect Web context."""
    lines = (text or "").splitlines()
    if len(lines) <= head_lines + tail_lines:
        return "\n".join(lines)
    omitted = len(lines) - head_lines - tail_lines
    return "\n".join(
        [
            *lines[:head_lines],
            f"... [truncated {omitted} middle lines] ...",
            *lines[-tail_lines:],
        ]
    )


def build_handoff_markdown(
    *,
    goal: str,
    modified_files: list[str],
    latest_error: str,
    ruled_out_attempts: list[str],
    max_bytes: int = 2048,
) -> str:
    """Build structured handoff.md strictly capped at <= 2 KiB."""
    files_str = "\n".join(f"- {f}" for f in modified_files) if modified_files else "- (none yet)"
    ruled_str = "\n".join(f"- {r}" for r in ruled_out_attempts) if ruled_out_attempts else "- (none)"
    err_snippet = truncate_error_log(latest_error, head_lines=8, tail_lines=16)

    content = (
        "# Account Handoff Context\n\n"
        f"## Goal\n{goal.strip()}\n\n"
        f"## Modified Files\n{files_str}\n\n"
        f"## Ruled-Out Attempts\n{ruled_str}\n\n"
        f"## Latest Failure / Status\n```\n{err_snippet}\n```\n"
    )
    encoded = content.encode("utf-8")
    if len(encoded) <= max_bytes:
        return content
    # Trim safely on UTF-8 boundary
    suffix = "\n...[handoff truncated to 2KiB]\n"
    budget = max_bytes - len(suffix.encode("utf-8"))
    trimmed = encoded[:budget].decode("utf-8", errors="ignore")
    return trimmed + suffix


class AccountPoolManager:
    """Manages family-account selection, 75% dual-threshold rotation, and state persistence."""

    def __init__(
        self,
        config: dict[str, Any],
        state_path: Path,
        *,
        usage_fetcher: Callable[[int], UsageSnapshot] | None = None,
        now_fn: Callable[[], float] = time.time,
    ) -> None:
        self.config = config
        self.state_path = state_path
        self.threshold_pct = int(config.get("switch_threshold_pct", 75))
        self.cache_ttl_sec = int(config.get("usage_cache_ttl_sec", 120))
        self._usage_fetcher = usage_fetcher or (lambda port: fetch_usage(port, timeout_sec=8.0))
        self._now = now_fn

    def _is_over_threshold(self, current_pct: int | None, weekly_pct: int | None) -> bool:
        if current_pct is not None and current_pct >= self.threshold_pct:
            return True
        if weekly_pct is not None and weekly_pct >= self.threshold_pct:
            return True
        return False

    def select_account(self, exclude_ids: set[str] | None = None) -> dict[str, Any] | None:
        """Select the highest-priority healthy enabled account below 75% on both 5h and weekly limits."""
        excluded = exclude_ids or set()
        state = load_state(self.state_path).get("accounts", {})
        now = self._now()

        candidates = sorted(
            [a for a in self.config.get("accounts", []) if a.get("enabled", True) and a["id"] not in excluded],
            key=lambda a: int(a.get("priority", 999)),
        )

        for acct in candidates:
            aid = acct["id"]
            st = state.get(aid, {})
            status = st.get("status", "unknown")

            # Never retry auth_expired accounts automatically
            if status == "auth_expired":
                continue

            # Respect active cooldown window
            cooldown_until = float(st.get("cooldown_until_ts", 0.0) or 0.0)
            if status == "cooldown" and now < cooldown_until:
                continue

            last_checked = float(st.get("last_checked_ts", 0.0) or 0.0)
            cache_valid = (
                status == "active"
                and last_checked > 0
                and (now - last_checked) < self.cache_ttl_sec
            )

            if cache_valid:
                c_pct = st.get("current_usage_pct")
                w_pct = st.get("weekly_limit_pct")
                if not self._is_over_threshold(c_pct, w_pct):
                    return acct
                continue

            # Refresh live usage via CDP / probe
            snap = self._usage_fetcher(int(acct["cdp_port"]))
            update_account_state(
                self.state_path,
                aid,
                {
                    "status": snap.status,
                    "current_usage_pct": snap.current_usage_pct,
                    "current_reset_text": snap.current_reset_text,
                    "weekly_limit_pct": snap.weekly_limit_pct,
                    "weekly_reset_text": snap.weekly_reset_text,
                    "last_checked_ts": snap.checked_ts or now,
                },
            )
            if not snap.ok:
                continue
            if self._is_over_threshold(snap.current_usage_pct, snap.weekly_limit_pct):
                update_account_state(self.state_path, aid, {"status": "cooldown", "cooldown_until_ts": now + 300})
                continue
            return acct

        return None

    def mark_rate_limited(self, account_id: str, cooldown_sec: int = 300) -> None:
        invalidate_usage_cache(self.state_path, account_id, cooldown_sec=cooldown_sec)

    def mark_auth_expired(self, account_id: str) -> None:
        update_account_state(self.state_path, account_id, {"status": "auth_expired", "last_checked_ts": 0.0})


@dataclass
class GitCheckpoint:
    repo_dir: Path
    staged_diff: str
    unstaged_diff: str
    untracked_before: set[str]


def create_git_checkpoint(repo_dir: Path) -> GitCheckpoint:
    """Capture staged index diff, unstaged working-tree diff, and untracked file list."""
    staged_proc = subprocess.run(
        ["git", "-C", str(repo_dir), "diff", "--cached", "--binary"],
        capture_output=True,
        text=True,
        check=True,
    )
    unstaged_proc = subprocess.run(
        ["git", "-C", str(repo_dir), "diff", "--binary"],
        capture_output=True,
        text=True,
        check=True,
    )
    untracked_proc = subprocess.run(
        ["git", "-C", str(repo_dir), "ls-files", "--others", "--exclude-standard"],
        capture_output=True,
        text=True,
        check=True,
    )
    untracked = {line.strip() for line in untracked_proc.stdout.splitlines() if line.strip()}
    return GitCheckpoint(
        repo_dir=repo_dir,
        staged_diff=staged_proc.stdout,
        unstaged_diff=unstaged_proc.stdout,
        untracked_before=untracked,
    )


def restore_git_checkpoint(checkpoint: GitCheckpoint) -> None:
    """Roll back index and working tree cleanly without losing pre-existing staged changes."""
    repo = str(checkpoint.repo_dir)
    subprocess.run(["git", "-C", repo, "reset", "--mixed", "HEAD"], capture_output=True, check=False)
    subprocess.run(["git", "-C", repo, "checkout", "--", "."], capture_output=True, check=False)

    untracked_now_proc = subprocess.run(
        ["git", "-C", repo, "ls-files", "--others", "--exclude-standard"],
        capture_output=True,
        text=True,
        check=False,
    )
    for line in untracked_now_proc.stdout.splitlines():
        rel = line.strip()
        if rel and rel not in checkpoint.untracked_before:
            target = checkpoint.repo_dir / rel
            if target.exists() or target.is_symlink():
                target.unlink()

    if checkpoint.staged_diff.strip():
        subprocess.run(
            ["git", "-C", repo, "apply", "--index", "--whitespace=nowarn", "-"],
            input=checkpoint.staged_diff,
            text=True,
            capture_output=True,
            check=False,
        )
    if checkpoint.unstaged_diff.strip():
        subprocess.run(
            ["git", "-C", repo, "apply", "--whitespace=nowarn", "-"],
            input=checkpoint.unstaged_diff,
            text=True,
            capture_output=True,
            check=False,
        )


def apply_patch_three_tier(repo_dir: Path, diff_text: str) -> tuple[bool, str, int]:
    """Apply unified diff with 3-tier tolerance; roll back immediately on --3way conflict.

    Returns (ok, message, tier_used).
    """
    checkpoint = create_git_checkpoint(repo_dir)
    with tempfile.NamedTemporaryFile("w", suffix=".patch", delete=False, encoding="utf-8") as tf:
        tf.write(diff_text)
        patch_path = Path(tf.name)

    try:
        repo = str(repo_dir)
        # Tier 1: strict git apply
        chk1 = subprocess.run(["git", "-C", repo, "apply", "--check", str(patch_path)], capture_output=True, text=True)
        if chk1.returncode == 0:
            app1 = subprocess.run(["git", "-C", repo, "apply", str(patch_path)], capture_output=True, text=True)
            if app1.returncode == 0:
                return True, "Applied cleanly (Tier 1)", 1

        # Tier 2: recount + ignore-whitespace
        chk2 = subprocess.run(
            ["git", "-C", repo, "apply", "--recount", "--ignore-whitespace", "--check", str(patch_path)],
            capture_output=True,
            text=True,
        )
        if chk2.returncode == 0:
            app2 = subprocess.run(
                ["git", "-C", repo, "apply", "--recount", "--ignore-whitespace", str(patch_path)],
                capture_output=True,
                text=True,
            )
            if app2.returncode == 0:
                return True, "Applied with --recount --ignore-whitespace (Tier 2)", 2

        # Tier 3: --3way merge; MUST roll back to checkpoint immediately on any conflict
        app3 = subprocess.run(
            ["git", "-C", repo, "apply", "--3way", str(patch_path)],
            capture_output=True,
            text=True,
        )
        unmerged = subprocess.run(["git", "-C", repo, "ls-files", "-u"], capture_output=True, text=True)
        conflict_chk = subprocess.run(["git", "-C", repo, "diff", "--check"], capture_output=True, text=True)
        has_conflict = (
            app3.returncode != 0
            or bool(unmerged.stdout.strip())
            or "leftover conflict marker" in (conflict_chk.stdout + conflict_chk.stderr).lower()
        )
        if not has_conflict:
            return True, "Applied via --3way merge (Tier 3)", 3

        # Mandatory rollback before format-retry
        restore_git_checkpoint(checkpoint)
        err_detail = (app3.stderr or chk2.stderr or chk1.stderr).strip()
        return False, f"Patch apply failed all 3 tiers (rolled back to checkpoint): {err_detail}", 3
    finally:
        try:
            patch_path.unlink()
        except OSError:
            pass


def run_test_command_isolated(
    test_cmd: str, repo_dir: Path, timeout_sec: int = 180
) -> tuple[bool, str, bool]:
    """Execute test command in its own process group and killpg the entire tree on timeout.

    Returns (passed, truncated_output, timed_out).
    """
    proc = subprocess.Popen(
        test_cmd,
        shell=True,
        cwd=str(repo_dir),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout_sec)
        combined = f"{stdout}\n{stderr}".strip()
        return proc.returncode == 0, truncate_error_log(combined), False
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            stdout, stderr = proc.communicate(timeout=3)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            stdout, stderr = proc.communicate()
        combined = f"TEST TIMEOUT after {timeout_sec}s (process group terminated)\n{stdout}\n{stderr}".strip()
        return False, truncate_error_log(combined), True


def _load_prompt_template(mode: str) -> str:
    mapping = {
        "dev": PROMPTS_DIR / "dev_patch.md",
        "audit": PROMPTS_DIR / "audit.md",
        "fix-cua": PROMPTS_DIR / "fix_cua.md",
    }
    path = mapping.get(mode, PROMPTS_DIR / "dev_patch.md")
    if path.exists():
        return path.read_text(encoding="utf-8")
    return ""


def _list_modified_files(repo_dir: Path) -> list[str]:
    proc = subprocess.run(
        ["git", "-C", str(repo_dir), "status", "--porcelain"],
        capture_output=True,
        text=True,
        check=False,
    )
    return [line[3:].strip() for line in proc.stdout.splitlines() if len(line) >= 4]


def audit_report_has_p0(report: dict[str, Any] | None) -> bool:
    """Return True if structured audit JSON reports any P0 / critical blocking finding."""
    if not isinstance(report, dict):
        return False
    summary = report.get("severity_summary") or {}
    if isinstance(summary, dict):
        for key in ("p0", "P0", "critical", "CRITICAL"):
            val = summary.get(key)
            if isinstance(val, int) and val > 0:
                return True
    findings = report.get("findings") or []
    if isinstance(findings, list):
        for item in findings:
            if not isinstance(item, dict):
                continue
            sev = str(item.get("severity", "")).upper()
            if sev in ("P0", "CRITICAL") or item.get("blocking") is True:
                return True
    return False


def _collect_git_diff_for_audit(repo_dir: Path) -> str:
    """Collect staged + unstaged diff for incremental --mode audit --scope diff."""
    proc = subprocess.run(
        ["git", "-C", str(repo_dir), "diff", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode == 0 and proc.stdout.strip():
        return proc.stdout
    fallback = subprocess.run(
        ["git", "-C", str(repo_dir), "diff"],
        capture_output=True,
        text=True,
        check=False,
    )
    return fallback.stdout


def _resolve_engine(engine_name: str, config: dict[str, Any]) -> WebDispatchEngine:
    chosen = engine_name
    if chosen == "auto":
        cfg_default = str(config.get("default_engine", "local-cdp")).strip().lower()
        chosen = cfg_default if cfg_default in ("local-cdp", "remote-mcp") else "local-cdp"
    if chosen == "remote-mcp":
        return RemoteMCPEngine(config)
    return LocalCDPEngine(config)


def run_dev_loop(
    *,
    repo_dir: Path,
    task_text: str,
    test_cmd: str = "",
    mode: str = "dev",
    scope: str = "diff",
    engine_name: str = "auto",
    include_patterns: list[str] | None = None,
    attachments: list[Path] | None = None,
    max_rounds: int = 3,
    test_timeout_sec: int = 180,
    config: dict[str, Any],
    state_path: Path,
    pool: AccountPoolManager | None = None,
    engine: WebDispatchEngine | None = None,
) -> tuple[int, dict[str, Any]]:
    """Run the autonomous Web dispatch -> patch apply -> local test verification loop."""
    pool_mgr = pool or AccountPoolManager(config, state_path)
    active_engine = engine if engine is not None else _resolve_engine(engine_name, config)

    template = _load_prompt_template(mode)
    base_attachments = list(attachments or [])
    ruled_out: list[str] = []
    latest_error = ""
    last_account_id: str | None = None
    round_num = 0
    format_retries_this_round = 0

    with tempfile.TemporaryDirectory(prefix="agy-web-loop-") as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        pack_repo = not (mode == "audit" and scope == "diff")
        diff_context_path: Path | None = None
        if mode == "audit" and scope == "diff":
            diff_text = _collect_git_diff_for_audit(repo_dir)
            diff_context_path = tmp_dir / "audit_diff.patch"
            diff_context_path.write_text(diff_text or "(no uncommitted diff)\n", encoding="utf-8")

        while round_num < max_rounds:
            account = pool_mgr.select_account()
            if account is None:
                return EXIT_POOL_EXHAUSTED, {"status": "POOL_EXHAUSTED", "rounds": round_num}

            aid = account["id"]
            switched = last_account_id is not None and last_account_id != aid
            last_account_id = aid
            new_chat = True if (round_num == 0 or switched) else False

            prompt_parts = [template, f"\n## Task\n{task_text.strip()}\n"]
            round_attachments = list(base_attachments)
            if diff_context_path is not None:
                round_attachments.append(diff_context_path)

            if switched:
                handoff_md = build_handoff_markdown(
                    goal=task_text,
                    modified_files=_list_modified_files(repo_dir),
                    latest_error=latest_error,
                    ruled_out_attempts=ruled_out,
                )
                handoff_path = tmp_dir / "handoff.md"
                handoff_path.write_text(handoff_md, encoding="utf-8")
                round_attachments.append(handoff_path)
                prompt_parts.append(f"\n{handoff_md}\n")
            elif latest_error:
                prompt_parts.append(f"\n## Feedback from Previous Attempt\n```\n{latest_error}\n```\n")

            prompt_file = tmp_dir / f"prompt_r{round_num}_{format_retries_this_round}.md"
            prompt_file.write_text("\n".join(prompt_parts), encoding="utf-8")

            if isinstance(active_engine, LocalCDPEngine):
                result: EngineResult = active_engine.dispatch(
                    account=account,
                    task_prompt_path=prompt_file,
                    attachments=round_attachments,
                    repo_dir=repo_dir,
                    mode=mode,
                    new_chat=new_chat,
                    scope=scope,
                    include_patterns=include_patterns,
                    pack_repo=pack_repo,
                )
            else:
                result = active_engine.dispatch(
                    account=account,
                    task_prompt_path=prompt_file,
                    attachments=round_attachments,
                    repo_dir=repo_dir,
                    mode=mode,
                    new_chat=new_chat,
                )

            # Handle engine-level errors
            if not result.ok:
                code = result.error_code
                if code == ErrorCode.SECRETLINT_BLOCKED:
                    print(f"SECRETLINT_BLOCKED: {result.error_message}", file=sys.stderr)
                    return EXIT_FATAL, {"status": "SECRETLINT_BLOCKED", "error": result.error_message}
                if code == ErrorCode.CONTEXT_TOO_LARGE:
                    print(f"CONTEXT_TOO_LARGE: {result.error_message}", file=sys.stderr)
                    return EXIT_CONTEXT_TOO_LARGE, {"status": "CONTEXT_TOO_LARGE", "error": result.error_message}
                if code == ErrorCode.NEEDS_HUMAN:
                    print(f"NEEDS_HUMAN: {result.error_message}", file=sys.stderr)
                    return EXIT_NEEDS_HUMAN, {"status": "NEEDS_HUMAN", "account": aid, "error": result.error_message}
                if code == ErrorCode.AUTH_EXPIRED:
                    pool_mgr.mark_auth_expired(aid)
                    continue
                if code == ErrorCode.RATE_LIMITED:
                    pool_mgr.mark_rate_limited(aid)
                    continue
                if code == ErrorCode.TRUNCATED_OUTPUT and format_retries_this_round < 1:
                    format_retries_this_round += 1
                    latest_error = f"Previous response was truncated or missing Sentinels: {result.error_message}. Re-emit complete patch/report."
                    continue
                return EXIT_FATAL, {"status": str(code or "ENGINE_ERROR"), "error": result.error_message}

            # Audit mode enforces P0 blocking gate (exit code 4 per AGENTS.md)
            if mode == "audit":
                if audit_report_has_p0(result.audit_report):
                    return EXIT_AUDIT_P0_BLOCKED, {
                        "status": "AUDIT_P0_BLOCKED",
                        "account": aid,
                        "audit_report": result.audit_report,
                        "unified_diff": result.unified_diff,
                    }
                return EXIT_OK, {
                    "status": "AUDIT_OK",
                    "account": aid,
                    "audit_report": result.audit_report,
                    "unified_diff": result.unified_diff,
                }

            # Apply unified diff with 3-tier tolerance
            ok_apply, apply_msg, tier = apply_patch_three_tier(repo_dir, result.unified_diff or "")
            if not ok_apply:
                if format_retries_this_round < 1:
                    format_retries_this_round += 1
                    latest_error = f"Patch failed to apply cleanly ({apply_msg}). Please output a clean unified diff against current files."
                    continue
                ruled_out.append(f"Round {round_num + 1}: patch apply failed ({apply_msg[:120]})")
                latest_error = apply_msg
                round_num += 1
                format_retries_this_round = 0
                continue

            # Patch applied! Run local verification command if provided
            format_retries_this_round = 0
            if not test_cmd.strip():
                return EXIT_OK, {"status": "PATCH_APPLIED", "account": aid, "tier": tier, "rounds": round_num + 1}

            passed, test_out, timed_out = run_test_command_isolated(
                test_cmd, repo_dir, timeout_sec=test_timeout_sec
            )
            if passed:
                return EXIT_OK, {
                    "status": "TESTS_PASSED",
                    "account": aid,
                    "tier": tier,
                    "rounds": round_num + 1,
                }

            round_num += 1
            tag = "timeout" if timed_out else "test failure"
            ruled_out.append(f"Round {round_num} ({aid}): {tag}")
            latest_error = test_out

    return EXIT_MAX_ROUNDS, {
        "status": "MAX_ROUNDS_EXHAUSTED",
        "rounds": round_num,
        "latest_error": latest_error,
        "escalation_hint": "Escalate to agy --effort xhigh or Claude/3P pool.",
    }


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="agy-web-bridge autonomous dev/audit/fix-cua loop")
    p.add_argument("--repo", required=True, help="Target Git repository path")
    p.add_argument("--task", default="", help="Task prompt string")
    p.add_argument("--task-file", default="", help="Path to Markdown task file")
    p.add_argument("--test-cmd", default="", help="Local test command (e.g. pytest -q)")
    p.add_argument("--mode", choices=("dev", "audit", "fix-cua"), default="dev")
    p.add_argument("--scope", choices=("diff", "full"), default="diff")
    p.add_argument("--engine", choices=("auto", "local-cdp", "remote-mcp"), default="auto")
    p.add_argument("--include", action="append", default=[], help="Repomix include glob(s)")
    p.add_argument("--attach", action="append", default=[], help="Additional attachment file(s) (e.g. failure PNG)")
    p.add_argument("--max-rounds", type=int, default=3)
    p.add_argument("--test-timeout", type=int, default=180)
    p.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    p.add_argument("--state", default=str(DEFAULT_STATE_PATH))
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cfg_path = Path(args.config)
    if not cfg_path.exists():
        print(f"Config not found: {cfg_path}. Run account_mgr.py add family-1 first.", file=sys.stderr)
        return EXIT_FATAL
    config = json.loads(cfg_path.read_text(encoding="utf-8"))

    task_text = args.task
    if args.task_file:
        task_text = Path(args.task_file).read_text(encoding="utf-8")
    if not task_text.strip():
        print("Either --task or --task-file must be provided.", file=sys.stderr)
        return EXIT_FATAL

    code, summary = run_dev_loop(
        repo_dir=Path(args.repo).resolve(),
        task_text=task_text,
        test_cmd=args.test_cmd,
        mode=args.mode,
        scope=args.scope,
        engine_name=args.engine,
        include_patterns=args.include or None,
        attachments=[Path(p).resolve() for p in args.attach],
        max_rounds=args.max_rounds,
        test_timeout_sec=args.test_timeout,
        config=config,
        state_path=Path(args.state),
    )
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return code


if __name__ == "__main__":
    sys.exit(main())
