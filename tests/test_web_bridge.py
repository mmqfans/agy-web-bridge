"""Comprehensive unit & integration test suite for agy-web-bridge (v2.1 Dual-Engine)."""

from __future__ import annotations

import concurrent.futures
import io
import json
import os
import signal
import subprocess
import sys
import time
from contextlib import redirect_stderr
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

WEB_BRIDGE_DIR = Path(__file__).resolve().parents[1] / "web-bridge"
if str(WEB_BRIDGE_DIR) not in sys.path:
    sys.path.insert(0, str(WEB_BRIDGE_DIR))

import cdp_usage
from engines.base import (
    AUDIT_BEGIN,
    AUDIT_END,
    END_OF_RESPONSE,
    PATCH_BEGIN,
    PATCH_END,
    EngineResult,
    ErrorCode,
    WebDispatchEngine,
    extract_audit_and_validate,
    extract_patch_and_validate,
)
from engines.local_cdp import LocalCDPEngine, cleanup_stale_tmp_files, pack_repo_with_repomix
from engines.remote_mcp import check_gemlatch_version, sync_tracked_changes_to_worktree
from web_dev_loop import (
    EXIT_CONTEXT_TOO_LARGE,
    EXIT_FATAL,
    EXIT_MAX_ROUNDS,
    EXIT_OK,
    EXIT_POOL_EXHAUSTED,
    AccountPoolManager,
    apply_patch_three_tier,
    build_handoff_markdown,
    run_dev_loop,
    run_test_command_isolated,
    truncate_error_log,
)


def _init_git_repo(repo: Path) -> None:
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test User"], check=True)


def _sample_config(tmp_path: Path) -> dict[str, Any]:
    return {
        "schema_version": 2,
        "default_engine": "auto",
        "switch_threshold_pct": 75,
        "usage_cache_ttl_sec": 120,
        "tmp_root": str(tmp_path / "tmp"),
        "local_cdp": {
            "max_context_tokens": 500_000,
            "allow_compress_in_audit": True,
            "secretlint_fail_closed": True,
        },
        "accounts": [
            {"id": "family-1", "cdp_port": 9222, "priority": 1, "enabled": True},
            {"id": "family-2", "cdp_port": 9223, "priority": 2, "enabled": True},
            {"id": "family-3", "cdp_port": 9224, "priority": 3, "enabled": True},
        ],
    }


# ---------------------------------------------------------------------------
# 1. Sentinel Validation
# ---------------------------------------------------------------------------
def test_sentinel_patch_extraction_and_truncation():
    valid = f"Some explanation\n{PATCH_BEGIN}\n```diff\n--- a/x.py\n+++ b/x.py\n```\n{PATCH_END}\n{END_OF_RESPONSE}\n"
    diff, truncated, err = extract_patch_and_validate(valid)
    assert not truncated and err == ""
    assert diff == "--- a/x.py\n+++ b/x.py\n"

    truncated_raw = f"{PATCH_BEGIN}\n--- a/x.py\n+++ b/x.py\n{PATCH_END}\n"  # missing END_OF_RESPONSE
    diff2, truncated2, _ = extract_patch_and_validate(truncated_raw)
    assert diff2 is None and truncated2 is True


def test_sentinel_audit_extraction():
    raw = (
        f'{AUDIT_BEGIN}\n{{"severity_summary": {{"high": 1}}, "findings": []}}\n{AUDIT_END}\n'
        f"{PATCH_BEGIN}\n--- a/a.py\n+++ b/a.py\n{PATCH_END}\n{END_OF_RESPONSE}\n"
    )
    report, patch_text, truncated, err = extract_audit_and_validate(raw)
    assert not truncated and err == ""
    assert report == {"severity_summary": {"high": 1}, "findings": []}
    assert patch_text == "--- a/a.py\n+++ b/a.py\n"


# ---------------------------------------------------------------------------
# 2. Dual-Engine Routing, Repomix 500K Threshold & Secretlint Fail-Closed
# ---------------------------------------------------------------------------
def test_repomix_dev_oversize_returns_context_too_large_without_compress(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    tmp_root = tmp_path / "tmp"
    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        out_idx = cmd.index("--output") + 1
        Path(cmd[out_idx]).write_text("<repo>big</repo>", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="Total Tokens: 620,000\n", stderr="")

    with patch("engines.local_cdp._resolve_repomix_cmd", return_value=["repomix"]), patch(
        "engines.local_cdp.subprocess.run", side_effect=fake_run
    ):
        res = pack_repo_with_repomix(repo, tmp_root, mode="dev", max_context_tokens=500_000)

    assert not res.ok
    assert res.error_code == ErrorCode.CONTEXT_TOO_LARGE
    assert len(calls) == 1
    assert "--compress" not in calls[0]
    assert list(tmp_root.glob("repomix-*.xml")) == []


def test_repomix_audit_full_retries_with_compress(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    tmp_root = tmp_path / "tmp"
    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        out_idx = cmd.index("--output") + 1
        Path(cmd[out_idx]).write_text("<repo>ok</repo>", encoding="utf-8")
        if "--compress" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="Total Tokens: 320,000\n", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="Total Tokens: 650,000\n", stderr="")

    with patch("engines.local_cdp._resolve_repomix_cmd", return_value=["repomix"]), patch(
        "engines.local_cdp.subprocess.run", side_effect=fake_run
    ):
        res = pack_repo_with_repomix(repo, tmp_root, mode="audit", scope="full", max_context_tokens=500_000)

    assert res.ok and res.compressed is True and res.token_count == 320_000
    assert len(calls) == 2 and "--compress" in calls[1]
    assert res.xml_path is not None and res.xml_path.exists()
    res.xml_path.unlink()


def test_secretlint_fail_closed_emits_stderr_and_exit_1(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(repo)
    cfg = _sample_config(tmp_path)
    state_path = tmp_path / "state.json"

    def fake_run(cmd, **kwargs):
        return subprocess.CompletedProcess(
            cmd, 1, stdout="Suspicious Files Results: 1 suspicious file detected by secretlint", stderr=""
        )

    pool = AccountPoolManager(
        cfg,
        state_path,
        usage_fetcher=lambda _p: cdp_usage.UsageSnapshot(
            ok=True, status="active", current_usage_pct=20, weekly_limit_pct=15, checked_ts=time.time()
        ),
    )

    stderr_buf = io.StringIO()
    with patch("engines.local_cdp._resolve_repomix_cmd", return_value=["repomix"]), patch(
        "engines.local_cdp.subprocess.run", side_effect=fake_run
    ), redirect_stderr(stderr_buf):
        code, info = run_dev_loop(
            repo_dir=repo,
            task_text="Refactor module",
            config=cfg,
            state_path=state_path,
            pool=pool,
            engine=LocalCDPEngine(cfg),
        )

    assert code == EXIT_FATAL
    assert info["status"] == "SECRETLINT_BLOCKED"
    assert "SECRETLINT_BLOCKED" in stderr_buf.getvalue()


def test_stale_tmp_cleanup(tmp_path: Path):
    tmp_root = tmp_path / "tmp"
    tmp_root.mkdir()
    old_file = tmp_root / "repomix-old.xml"
    new_file = tmp_root / "repomix-new.xml"
    old_file.write_text("old", encoding="utf-8")
    new_file.write_text("new", encoding="utf-8")
    old_ts = time.time() - 7200
    os.utime(old_file, (old_ts, old_ts))

    removed = cleanup_stale_tmp_files(tmp_root, max_age_sec=3600)
    assert removed == 1
    assert not old_file.exists() and new_file.exists()


# ---------------------------------------------------------------------------
# 3. Usage Parsing, 75% Auto-Rotation, Rate-Limit Invalidation & flock
# ---------------------------------------------------------------------------
def test_usage_parsing_and_75_pct_rotation_with_handoff(tmp_path: Path):
    snap_ok = cdp_usage.parse_usage_text("Current usage\n74%\nResets in 3 hr\nWeekly limit\n30%\nResets Mon")
    assert snap_ok.ok and snap_ok.current_usage_pct == 74 and snap_ok.weekly_limit_pct == 30

    snap_auth = cdp_usage.parse_usage_text("Please sign in to continue")
    assert not snap_auth.ok and snap_auth.status == "auth_expired"

    cfg = _sample_config(tmp_path)
    state_path = tmp_path / "state.json"

    # family-1: 76% (5h over threshold), family-2: auth_expired (skipped), family-3: 25% (selected)
    usage_map = {
        9222: cdp_usage.UsageSnapshot(ok=True, status="active", current_usage_pct=76, weekly_limit_pct=20, checked_ts=time.time()),
        9223: cdp_usage.UsageSnapshot(ok=False, status="auth_expired", checked_ts=time.time()),
        9224: cdp_usage.UsageSnapshot(ok=True, status="active", current_usage_pct=25, weekly_limit_pct=40, checked_ts=time.time()),
    }
    pool = AccountPoolManager(cfg, state_path, usage_fetcher=lambda port: usage_map[port])
    chosen = pool.select_account()
    assert chosen is not None and chosen["id"] == "family-3"

    # Weekly limit >= 75% also triggers rotation
    usage_map[9224] = cdp_usage.UsageSnapshot(ok=True, status="active", current_usage_pct=10, weekly_limit_pct=78, checked_ts=time.time())
    pool.mark_rate_limited("family-3", cooldown_sec=0)  # force refresh
    # After cooldown=0 and 78% weekly, all accounts are exhausted
    assert pool.select_account() is None


def test_rate_limited_invalidates_cache_and_switches_with_handoff(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(repo)
    (repo / "app.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)

    cfg = _sample_config(tmp_path)
    state_path = tmp_path / "state.json"
    usage_map = {
        9222: cdp_usage.UsageSnapshot(ok=True, status="active", current_usage_pct=40, weekly_limit_pct=20, checked_ts=time.time()),
        9223: cdp_usage.UsageSnapshot(ok=True, status="active", current_usage_pct=10, weekly_limit_pct=10, checked_ts=time.time()),
        9224: cdp_usage.UsageSnapshot(ok=True, status="active", current_usage_pct=10, weekly_limit_pct=10, checked_ts=time.time()),
    }
    pool = AccountPoolManager(cfg, state_path, usage_fetcher=lambda port: usage_map[port])

    seen_calls: list[tuple[str, bool, list[str]]] = []

    class FakeEngine(WebDispatchEngine):
        name = "fake"

        def dispatch(self, account, task_prompt_path, attachments, repo_dir, mode="dev", new_chat=True, timeout_sec=300):
            seen_calls.append((account["id"], new_chat, [p.name for p in attachments]))
            if account["id"] == "family-1":
                return EngineResult(ok=False, error_code=ErrorCode.RATE_LIMITED, error_message="429")
            patch_str = (
                "--- a/app.py\n+++ b/app.py\n@@ -1,2 +1,2 @@\n def add(a, b):\n-    return a - b\n+    return a + b\n"
            )
            return EngineResult(ok=True, unified_diff=patch_str)

    code, info = run_dev_loop(
        repo_dir=repo,
        task_text="Fix add()",
        test_cmd="python3 -c 'import app; assert app.add(2, 3) == 5'",
        config=cfg,
        state_path=state_path,
        pool=pool,
        engine=FakeEngine(),
    )
    assert code == EXIT_OK
    assert info["account"] == "family-2"
    assert seen_calls[0][0] == "family-1"
    assert seen_calls[1][0] == "family-2" and seen_calls[1][1] is True and "handoff.md" in seen_calls[1][2]
    # Verify family-1 cache was invalidated immediately
    st = cdp_usage.load_state(state_path)["accounts"]["family-1"]
    assert st["last_checked_ts"] == 0.0 and st["status"] == "cooldown"


def test_handoff_markdown_size_cap():
    md = build_handoff_markdown(
        goal="Big refactor " * 50,
        modified_files=[f"src/file_{i}.py" for i in range(40)],
        latest_error="AssertionError: " + ("x" * 3000),
        ruled_out_attempts=[f"Attempt {i}: failed due to mismatch" for i in range(20)],
    )
    assert len(md.encode("utf-8")) <= 2048


def test_concurrent_flock_state_updates(tmp_path: Path):
    state_path = tmp_path / "accounts_state.json"

    def worker(idx: int) -> None:
        cdp_usage.update_account_state(state_path, f"family-{idx}", {"current_usage_pct": idx * 5, "status": "active"})

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        list(ex.map(worker, range(16)))

    data = cdp_usage.load_state(state_path)
    assert len(data["accounts"]) == 16
    for i in range(16):
        assert data["accounts"][f"family-{i}"]["current_usage_pct"] == i * 5


# ---------------------------------------------------------------------------
# 4. 3-Tier git apply & Mandatory Rollback on --3way Conflict
# ---------------------------------------------------------------------------
def test_three_tier_git_apply_and_rollback_on_conflict(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(repo)
    (repo / "calc.py").write_text("def mul(a, b):\n    return a * b\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)

    # Tier 1 clean apply
    good_patch = "--- a/calc.py\n+++ b/calc.py\n@@ -1,2 +1,2 @@\n def mul(a, b):\n-    return a * b\n+    return (a * b) + 0\n"
    ok1, _, tier1 = apply_patch_three_tier(repo, good_patch)
    assert ok1 and tier1 == 1
    assert "(a * b) + 0" in (repo / "calc.py").read_text(encoding="utf-8")

    # Conflicting patch that cannot apply even with --3way -> MUST roll back cleanly to pre-patch state
    before_content = (repo / "calc.py").read_text(encoding="utf-8")
    bad_patch = (
        "--- a/calc.py\n+++ b/calc.py\n@@ -1,2 +1,2 @@\n def nonexistent(x):\n-    return 999\n+    return 1000\n"
    )
    ok_bad, msg_bad, _ = apply_patch_three_tier(repo, bad_patch)
    assert not ok_bad
    assert "rolled back" in msg_bad
    assert (repo / "calc.py").read_text(encoding="utf-8") == before_content
    unmerged = subprocess.run(["git", "-C", str(repo), "ls-files", "-u"], capture_output=True, text=True)
    assert unmerged.stdout.strip() == ""


# ---------------------------------------------------------------------------
# 5. Process-Group Isolated Test Runner & Error Truncation
# ---------------------------------------------------------------------------
def test_error_truncation_and_killpg_timeout(tmp_path: Path):
    lines = [f"line-{i}" for i in range(150)]
    trunc = truncate_error_log("\n".join(lines), head_lines=20, tail_lines=60)
    assert "line-0" in trunc and "line-19" in trunc
    assert "truncated 70 middle lines" in trunc
    assert "line-90" in trunc and "line-149" in trunc

    pid_file = tmp_path / "child.pid"
    sleeper = tmp_path / "sleep_child.py"
    sleeper.write_text(
        f"import os, time\nopen({str(pid_file)!r}, 'w').write(str(os.getpid()))\ntime.sleep(30)\n",
        encoding="utf-8",
    )
    cmd = f"{sys.executable} {sleeper}"
    passed, out, timed_out = run_test_command_isolated(cmd, tmp_path, timeout_sec=1)
    assert not passed and timed_out is True
    assert "TEST TIMEOUT" in out
    if pid_file.exists():
        child_pid = int(pid_file.read_text().strip())
        time.sleep(0.2)
        with pytest.raises(ProcessLookupError):
            os.kill(child_pid, 0)


# ---------------------------------------------------------------------------
# 6. Remote MCP Worktree Unidirectional Sync (Deletions, Renames, Exclusions)
# ---------------------------------------------------------------------------
def test_remote_mcp_worktree_sync_deletions_renames_and_env_exclusion(tmp_path: Path):
    main_repo = tmp_path / "main"
    wt_dir = tmp_path / "wt"
    main_repo.mkdir()
    _init_git_repo(main_repo)

    (main_repo / "keep.py").write_text("v1\n", encoding="utf-8")
    (main_repo / "to_delete.py").write_text("bye\n", encoding="utf-8")
    (main_repo / "old_name.py").write_text("rename me\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(main_repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(main_repo), "commit", "-q", "-m", "init"], check=True)
    subprocess.run(["git", "-C", str(main_repo), "worktree", "add", "--detach", str(wt_dir), "HEAD"], check=True)

    # Mutate main_repo: modify, delete, rename, plus add .env & untracked file
    (main_repo / "keep.py").write_text("v2\n", encoding="utf-8")
    (main_repo / "to_delete.py").unlink()
    subprocess.run(["git", "-C", str(main_repo), "mv", "old_name.py", "new_name.py"], check=True)
    (main_repo / ".env").write_text("SECRET=123\n", encoding="utf-8")
    (main_repo / "untracked.tmp").write_text("noise\n", encoding="utf-8")

    stats = sync_tracked_changes_to_worktree(main_repo, wt_dir)
    assert stats["copied"] >= 2
    assert stats["deleted"] >= 2
    assert (wt_dir / "keep.py").read_text(encoding="utf-8") == "v2\n"
    assert not (wt_dir / "to_delete.py").exists()
    assert not (wt_dir / "old_name.py").exists()
    assert (wt_dir / "new_name.py").exists()
    assert not (wt_dir / ".env").exists()
    assert not (wt_dir / "untracked.tmp").exists()


def test_gemlatch_version_check():
    with patch("engines.remote_mcp.shutil.which", return_value="/usr/local/bin/gemlatch"), patch(
        "engines.remote_mcp.subprocess.run",
        return_value=subprocess.CompletedProcess(["gemlatch"], 0, stdout="gemlatch 0.5.2\n", stderr=""),
    ):
        ok, msg = check_gemlatch_version("0.5.2")
        assert ok and "0.5.2" in msg

    with patch("engines.remote_mcp.shutil.which", return_value="/usr/local/bin/gemlatch"), patch(
        "engines.remote_mcp.subprocess.run",
        return_value=subprocess.CompletedProcess(["gemlatch"], 0, stdout="gemlatch 0.4.9\n", stderr=""),
    ):
        ok_old, _ = check_gemlatch_version("0.5.2")
        assert not ok_old


# ---------------------------------------------------------------------------
# 7. Security Audit Regression Tests (P0 / P1 / P2 Fixes)
# ---------------------------------------------------------------------------
def test_cmd_remove_purge_blocks_outside_profile_root_and_symlink(tmp_path: Path):
    import account_mgr

    profile_root = tmp_path / "profiles"
    profile_root.mkdir()
    outside_dir = tmp_path / "outside_important"
    outside_dir.mkdir()
    (outside_dir / "keep.txt").write_text("precious", encoding="utf-8")

    symlink_profile = profile_root / "sym-acct"
    symlink_profile.symlink_to(outside_dir)

    cfg_path = tmp_path / "accounts.local.json"
    state_path = tmp_path / "accounts_state.json"
    account_mgr.save_config(
        cfg_path,
        {
            "schema_version": 2,
            "profile_root": str(profile_root),
            "accounts": [
                {"id": "escape", "cdp_port": 9222, "user_data_dir": str(outside_dir), "priority": 1, "enabled": True},
                {"id": "sym", "cdp_port": 9223, "user_data_dir": str(symlink_profile), "priority": 2, "enabled": True},
            ],
        },
    )

    rc_escape = account_mgr.main(["--config", str(cfg_path), "--state", str(state_path), "remove", "escape", "--purge"])
    rc_sym = account_mgr.main(["--config", str(cfg_path), "--state", str(state_path), "remove", "sym", "--purge"])
    assert rc_escape == 1
    assert rc_sym == 1
    assert (outside_dir / "keep.txt").exists()


def test_remote_mcp_blocks_symlinks_nested_env_and_syncs_head(tmp_path: Path):
    main_repo = tmp_path / "main"
    wt_dir = tmp_path / "wt"
    secret_outside = tmp_path / "host_secret.txt"
    secret_outside.write_text("TOP_SECRET", encoding="utf-8")

    main_repo.mkdir()
    _init_git_repo(main_repo)
    (main_repo / "base.py").write_text("v1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(main_repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(main_repo), "commit", "-q", "-m", "c1"], check=True)
    subprocess.run(["git", "-C", str(main_repo), "worktree", "add", "--detach", str(wt_dir), "HEAD"], check=True)

    # New commit on main_repo so worktree HEAD lags behind
    (main_repo / "committed_v2.py").write_text("new commit\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(main_repo), "add", "committed_v2.py"], check=True)
    subprocess.run(["git", "-C", str(main_repo), "commit", "-q", "-m", "c2"], check=True)

    # Stage a symlink pointing outside repo + a nested .env.prod file
    (main_repo / "leak_link.txt").symlink_to(secret_outside)
    (main_repo / "deploy").mkdir()
    (main_repo / "deploy" / ".env.prod").write_text("DB_PASS=abc\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(main_repo), "add", "leak_link.txt", "deploy/.env.prod"], check=True)

    stats = sync_tracked_changes_to_worktree(main_repo, wt_dir)
    assert stats["head_updated"] == 1
    assert stats["skipped_symlinks"] >= 1
    assert stats["skipped_sensitive"] >= 1
    assert (wt_dir / "committed_v2.py").read_text(encoding="utf-8") == "new commit\n"
    assert not (wt_dir / "leak_link.txt").exists()
    assert not (wt_dir / "deploy" / ".env.prod").exists()


def test_git_checkpoint_preserves_staged_and_unstaged_on_rollback(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(repo)
    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "b.py").write_text("y = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)

    # Pre-existing staged change in a.py AND unstaged change in b.py
    (repo / "a.py").write_text("x = 2\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "a.py"], check=True)
    (repo / "b.py").write_text("y = 2\n", encoding="utf-8")

    bad_patch = "--- a/a.py\n+++ a/a.py\n@@ -1 +1 @@\n-x = 999\n+x = 1000\n"
    ok, _, _ = apply_patch_three_tier(repo, bad_patch)
    assert not ok

    # Verify staged change in a.py is STILL staged, and unstaged change in b.py is preserved
    staged_out = subprocess.run(["git", "-C", str(repo), "diff", "--cached"], capture_output=True, text=True).stdout
    unstaged_out = subprocess.run(["git", "-C", str(repo), "diff"], capture_output=True, text=True).stdout
    assert "+x = 2" in staged_out
    assert "+y = 2" in unstaged_out


def test_audit_mode_blocks_p0_with_exit_4_and_scope_diff_skips_repomix(tmp_path: Path):
    from web_dev_loop import EXIT_AUDIT_P0_BLOCKED

    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(repo)
    (repo / "main.py").write_text("print(1)\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)
    (repo / "main.py").write_text("print(2)\n", encoding="utf-8")

    cfg = _sample_config(tmp_path)
    state_path = tmp_path / "state.json"
    pool = AccountPoolManager(
        cfg,
        state_path,
        usage_fetcher=lambda _p: cdp_usage.UsageSnapshot(
            ok=True, status="active", current_usage_pct=15, weekly_limit_pct=15, checked_ts=time.time()
        ),
    )

    seen_attachments: list[list[str]] = []

    def fake_driver(_port, _prompt_path, attachments, _new_chat, _timeout):
        seen_attachments.append([p.name for p in attachments])
        raw = (
            f'{AUDIT_BEGIN}\n{{"severity_summary": {{"P0": 1}}, "findings": [{{"severity": "P0", "title": "SQLi"}}]}}\n'
            f"{AUDIT_END}\n{END_OF_RESPONSE}\n"
        )
        return True, raw, None, ""

    with patch("engines.local_cdp.pack_repo_with_repomix", side_effect=AssertionError("Should NOT pack full repo on scope=diff")):
        code, info = run_dev_loop(
            repo_dir=repo,
            task_text="Audit diff",
            mode="audit",
            scope="diff",
            config=cfg,
            state_path=state_path,
            pool=pool,
            engine=LocalCDPEngine(cfg, driver_fn=fake_driver),
        )

    assert code == EXIT_AUDIT_P0_BLOCKED == 4
    assert info["status"] == "AUDIT_P0_BLOCKED"
    assert "audit_diff.patch" in seen_attachments[0]


def test_engine_auto_respects_config_default_engine(tmp_path: Path):
    from engines.remote_mcp import RemoteMCPEngine
    from web_dev_loop import _resolve_engine

    cfg = _sample_config(tmp_path)
    cfg["default_engine"] = "remote-mcp"
    eng = _resolve_engine("auto", cfg)
    assert isinstance(eng, RemoteMCPEngine)


def test_config_and_state_file_permissions_0600(tmp_path: Path):
    import account_mgr

    cfg_path = tmp_path / "accounts.local.json"
    state_path = tmp_path / "accounts_state.json"
    account_mgr.save_config(cfg_path, {"schema_version": 2, "accounts": []})
    cdp_usage.update_account_state(state_path, "family-1", {"status": "active", "current_usage_pct": 10})

    assert (cfg_path.stat().st_mode & 0o777) == 0o600
    assert (state_path.stat().st_mode & 0o777) == 0o600


def test_secretlint_no_false_positive_on_clean_repo_mentioning_api_key(tmp_path: Path):
    from engines.local_cdp import _detect_secretlint_block

    assert _detect_secretlint_block(0, "Security Check: No suspicious files detected.\nFile: docs/api_key_guide.md") is False
    assert _detect_secretlint_block(0, "Suspicious Files Results: 2 suspicious files detected") is True


def test_handoff_utf8_chinese_truncation_under_2kib():
    md = build_handoff_markdown(
        goal="中文重构任务目标 " * 100,
        modified_files=["src/核心模块.py"],
        latest_error="断言失败：" + ("错误信息" * 800),
        ruled_out_attempts=["已排除方案一：路径冲突"],
    )
    encoded = md.encode("utf-8")
    assert len(encoded) <= 2048
    # Must decode cleanly without raising UnicodeDecodeError
    assert encoded.decode("utf-8") == md

