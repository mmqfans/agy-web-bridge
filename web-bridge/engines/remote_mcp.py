"""Engine B (Optional, Huge Monorepos Only): External gemlatch + Read-Only Git Worktree.

License & Security invariants:
- Strictly invokes user-installed external `gemlatch` (>= v0.5.2, GPL-3.0-only) via subprocess.
  Never imports, vendors, or bundles gemlatch source code inside this MIT repository.
- Keeps the read-only git worktree HEAD synchronized with main repo HEAD before mirroring
  uncommitted tracked changes (modifications, additions, deletions, renames).
- Strictly excludes untracked files, symlinks, path-traversal escapes, and sensitive files
  (.env*, *.pem, *.key, secrets.*) at any directory depth.
- Maps gemlatch exit code 4 (needs_human) to ErrorCode.NEEDS_HUMAN.
"""

from __future__ import annotations

import fnmatch
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .base import (
    ErrorCode,
    EngineResult,
    WebDispatchEngine,
    extract_audit_and_validate,
    extract_patch_and_validate,
)

_SEMVER_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")
_EXCLUDED_GLOBS = (".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "secrets.*")


def parse_semver(version_str: str) -> tuple[int, int, int] | None:
    match = _SEMVER_RE.search(version_str or "")
    if not match:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def check_gemlatch_version(min_version: str = "0.5.2", binary: str = "gemlatch") -> tuple[bool, str]:
    """Verify external gemlatch binary exists and meets minimum version requirement."""
    resolved = shutil.which(binary)
    if not resolved:
        return False, f"External binary '{binary}' not found in PATH. Install gemlatch >= v{min_version}."
    try:
        proc = subprocess.run([resolved, "--version"], capture_output=True, text=True, timeout=10, check=False)
    except Exception as exc:
        return False, f"Failed to execute '{binary} --version': {exc}"

    raw = f"{proc.stdout} {proc.stderr}".strip()
    found_ver = parse_semver(raw)
    min_ver = parse_semver(min_version) or (0, 5, 2)
    if found_ver is None:
        return False, f"Could not parse gemlatch version from: {raw}"
    if found_ver < min_ver:
        return False, f"gemlatch v{'.'.join(map(str, found_ver))} < required v{min_version}"
    return True, f"gemlatch v{'.'.join(map(str, found_ver))}"


def _is_excluded_path(rel_path: str) -> bool:
    parts = Path(rel_path).parts
    for part in parts:
        if any(fnmatch.fnmatch(part, pat) for pat in _EXCLUDED_GLOBS):
            return True
    return any(fnmatch.fnmatch(rel_path, pat) for pat in _EXCLUDED_GLOBS)


def _safe_worktree_target(worktree_dir: Path, rel_path: str) -> Path | None:
    """Resolve target path inside worktree_dir, rejecting path traversal or symlink escape."""
    if not rel_path or Path(rel_path).is_absolute():
        return None
    root = worktree_dir.resolve()
    candidate = worktree_dir / rel_path
    # Check existing ancestor components do not include symlinks
    cur = worktree_dir
    for part in Path(rel_path).parts[:-1]:
        cur = cur / part
        if cur.is_symlink():
            return None
    try:
        resolved_parent = candidate.parent.resolve()
        if resolved_parent != root and not resolved_parent.is_relative_to(root):
            return None
        resolved_full = (resolved_parent / candidate.name)
        if not resolved_full.is_relative_to(root):
            return None
        return candidate
    except OSError:
        return None


def sync_worktree_head(main_repo: Path, worktree_dir: Path) -> bool:
    """Advance detached worktree HEAD to match main_repo HEAD if diverged. Returns True if updated."""
    main_head = subprocess.run(
        ["git", "-C", str(main_repo), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    wt_head = subprocess.run(
        ["git", "-C", str(worktree_dir), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    if main_head != wt_head:
        subprocess.run(
            ["git", "-C", str(worktree_dir), "checkout", "--detach", "--force", main_head],
            capture_output=True,
            text=True,
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(worktree_dir), "clean", "-fd"],
            capture_output=True,
            text=True,
            check=True,
        )
        return True
    return False


def sync_tracked_changes_to_worktree(main_repo: Path, worktree_dir: Path) -> dict[str, int]:
    """Synchronize worktree HEAD and unidirectionally mirror tracked uncommitted changes.

    Strictly excludes untracked files, symlinks, path-traversal escapes, and sensitive globs.
    """
    stats = {"copied": 0, "deleted": 0, "skipped_sensitive": 0, "skipped_symlinks": 0, "head_updated": 0}
    if sync_worktree_head(main_repo, worktree_dir):
        stats["head_updated"] = 1

    proc = subprocess.run(
        ["git", "-C", str(main_repo), "status", "--porcelain", "-z", "--untracked-files=no"],
        capture_output=True,
        timeout=30,
        check=True,
    )
    tokens = proc.stdout.decode("utf-8", errors="replace").split("\0")
    i = 0
    while i < len(tokens):
        entry = tokens[i]
        i += 1
        if not entry or len(entry) < 4:
            continue
        xy = entry[:2]
        path_a = entry[3:]

        # Rename or copy in porcelain -z emits two NUL-terminated paths: new_path then old_path
        if "R" in xy or "C" in xy:
            old_path = tokens[i] if i < len(tokens) else ""
            i += 1
            if old_path and not _is_excluded_path(old_path) and "R" in xy:
                dst_old = _safe_worktree_target(worktree_dir, old_path)
                if dst_old is not None and (dst_old.exists() or dst_old.is_symlink()):
                    dst_old.unlink()
                    stats["deleted"] += 1
            if _is_excluded_path(path_a):
                stats["skipped_sensitive"] += 1
                continue
            src = main_repo / path_a
            if src.is_symlink():
                stats["skipped_symlinks"] += 1
                continue
            dst = _safe_worktree_target(worktree_dir, path_a)
            if dst is None:
                stats["skipped_symlinks"] += 1
                continue
            if src.exists() and src.is_file():
                dst.parent.mkdir(parents=True, exist_ok=True)
                if dst.is_symlink():
                    dst.unlink()
                shutil.copy2(src, dst, follow_symlinks=False)
                stats["copied"] += 1
            continue

        if _is_excluded_path(path_a):
            stats["skipped_sensitive"] += 1
            continue

        src = main_repo / path_a
        dst = _safe_worktree_target(worktree_dir, path_a)
        if dst is None:
            stats["skipped_symlinks"] += 1
            continue

        if "D" in xy or not src.exists():
            if dst.exists() or dst.is_symlink():
                dst.unlink()
                stats["deleted"] += 1
        elif src.is_symlink():
            if dst.exists() or dst.is_symlink():
                dst.unlink()
            stats["skipped_symlinks"] += 1
        elif src.is_file():
            dst.parent.mkdir(parents=True, exist_ok=True)
            if dst.is_symlink():
                dst.unlink()
            shutil.copy2(src, dst, follow_symlinks=False)
            stats["copied"] += 1

    return stats


class RemoteMCPEngine(WebDispatchEngine):
    name = "remote-mcp"

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        cfg = config or {}
        rm = cfg.get("remote_mcp", {})
        self.min_gemlatch_version = str(rm.get("min_gemlatch_version", "0.5.2"))
        self.worktree_root = Path(
            os.path.expanduser(cfg.get("worktree_root", "~/.agy-web-bridge/worktrees"))
        ).resolve()

    def dispatch(
        self,
        account: dict[str, Any],
        task_prompt_path: Path,
        attachments: list[Path],
        repo_dir: Path,
        mode: str = "dev",
        new_chat: bool = True,
        timeout_sec: int = 300,
    ) -> EngineResult:
        ok_ver, ver_msg = check_gemlatch_version(self.min_gemlatch_version)
        if not ok_ver:
            return EngineResult(ok=False, error_code=ErrorCode.ENGINE_ERROR, error_message=ver_msg)

        worktree_dir = self.worktree_root / repo_dir.name
        if worktree_dir.exists():
            sync_tracked_changes_to_worktree(repo_dir, worktree_dir)

        cmd = [
            "gemlatch",
            "ask",
            "--cdp-port",
            str(account["cdp_port"]),
            "--prompt-file",
            str(task_prompt_path),
            "--timeout",
            str(timeout_sec),
        ]
        if account.get("mention"):
            cmd.extend(["--mention", str(account["mention"])])
        if new_chat:
            cmd.append("--new-chat")
        for att in attachments:
            cmd.extend(["--attach", str(att)])

        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_sec + 15, check=False)
        except subprocess.TimeoutExpired:
            return EngineResult(
                ok=False,
                truncated=True,
                error_code=ErrorCode.TRUNCATED_OUTPUT,
                error_message=f"gemlatch ask timed out after {timeout_sec}s",
            )

        if proc.returncode == 4:
            return EngineResult(
                ok=False,
                raw_text=proc.stdout,
                error_code=ErrorCode.NEEDS_HUMAN,
                error_message="gemlatch exited with code 4 (needs_human: login/CAPTCHA/permission card)",
            )
        if proc.returncode != 0:
            err_lower = f"{proc.stdout}\n{proc.stderr}".lower()
            if "rate limit" in err_lower or "usage limit" in err_lower:
                return EngineResult(
                    ok=False,
                    raw_text=proc.stdout,
                    error_code=ErrorCode.RATE_LIMITED,
                    error_message=proc.stderr.strip() or "Gemini Web rate limit hit",
                )
            return EngineResult(
                ok=False,
                raw_text=proc.stdout,
                error_code=ErrorCode.ENGINE_ERROR,
                error_message=f"gemlatch failed (rc={proc.returncode}): {proc.stderr.strip()[:400]}",
            )

        raw_text = proc.stdout
        if mode == "audit":
            report, patch_text, truncated, parse_err = extract_audit_and_validate(raw_text)
            if truncated or report is None:
                return EngineResult(
                    ok=False,
                    raw_text=raw_text,
                    truncated=truncated,
                    error_code=ErrorCode.TRUNCATED_OUTPUT if truncated else ErrorCode.ENGINE_ERROR,
                    error_message=parse_err,
                )
            return EngineResult(ok=True, raw_text=raw_text, unified_diff=patch_text, audit_report=report)

        diff_text, truncated, parse_err = extract_patch_and_validate(raw_text)
        if truncated or diff_text is None:
            return EngineResult(
                ok=False,
                raw_text=raw_text,
                truncated=truncated,
                error_code=ErrorCode.TRUNCATED_OUTPUT if truncated else ErrorCode.ENGINE_ERROR,
                error_message=parse_err,
            )
        return EngineResult(ok=True, raw_text=raw_text, unified_diff=diff_text)
