"""Engine A (Default, Zero Public Exposure): Local Repomix + Pluggable Local CDP Driver.

Security & Token invariants:
- Zero public ports, zero external tunnels, zero GPL dependencies.
- Repomix runs with Secretlint Fail-Closed: any detected secret aborts immediately with
  ErrorCode.SECRETLINT_BLOCKED (never strips or silently uploads).
- Coding modes (dev / fix-cua) NEVER enable Repomix --compress (strips function bodies).
  Only audit --scope full may opt into --compress when oversized.
- Temporary XML bundles live in ~/.agy-web-bridge/tmp (0700), cleaned via try/finally,
  atexit, and >1h stale-file sweep.
- Browser transport is decoupled via a pluggable local driver command (local_cdp.driver_cmd
  or AGY_WEB_CDP_DRIVER, e.g. hermes-gem-pw or a local CDP wrapper) or injected callable.
"""

from __future__ import annotations

import atexit
import os
import re
import shlex
import shutil
import subprocess
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .base import (
    ErrorCode,
    EngineResult,
    WebDispatchEngine,
    extract_audit_and_validate,
    extract_patch_and_validate,
)

_ACTIVE_TMP_FILES: set[Path] = set()
_TOKEN_RE = re.compile(r"Total\s+Tokens?\s*:\s*([\d,]+)", re.IGNORECASE)
_SECRETLINT_HINTS = (
    "secretlint",
    "suspicious file",
    "security check found",
    "potential secret",
    "detected secret",
    "api key",
    "private key",
)
_RATE_LIMIT_HINTS = (
    "reached your limit",
    "usage limit",
    "try again later",
    "too many requests",
    "rate_limited",
)

DriverFn = Callable[
    [int, Path, list[Path], bool, int],
    tuple[bool, str, ErrorCode | None, str],
]


def _atexit_cleanup() -> None:
    for path in list(_ACTIVE_TMP_FILES):
        try:
            if path.exists():
                path.unlink()
        except OSError:
            pass
        _ACTIVE_TMP_FILES.discard(path)


atexit.register(_atexit_cleanup)


def ensure_secure_tmp_dir(tmp_root: Path) -> Path:
    tmp_root.mkdir(parents=True, exist_ok=True)
    os.chmod(tmp_root, 0o700)
    return tmp_root


def cleanup_stale_tmp_files(tmp_root: Path, max_age_sec: int = 3600) -> int:
    """Remove stale XML packs older than max_age_sec (default 1 hour)."""
    if not tmp_root.exists():
        return 0
    now = time.time()
    removed = 0
    for item in tmp_root.glob("repomix-*.xml"):
        try:
            if now - item.stat().st_mtime > max_age_sec:
                item.unlink()
                removed += 1
        except OSError:
            pass
    return removed


@dataclass
class RepomixPackResult:
    ok: bool
    xml_path: Path | None = None
    token_count: int = 0
    compressed: bool = False
    error_code: ErrorCode | None = None
    error_message: str = ""


def _resolve_repomix_cmd() -> list[str]:
    found = shutil.which("repomix")
    if found:
        return [found]
    npx = shutil.which("npx")
    if npx:
        return [npx, "--yes", "repomix"]
    raise FileNotFoundError("Neither 'repomix' nor 'npx' found in PATH.")


def _parse_token_count(output_text: str, xml_path: Path) -> int:
    match = _TOKEN_RE.search(output_text or "")
    if match:
        return int(match.group(1).replace(",", ""))
    if xml_path.exists():
        return max(1, xml_path.stat().st_size // 4)
    return 0


_SUSPICIOUS_COUNT_RE = re.compile(r"(\d+)\s+suspicious\s+file", re.IGNORECASE)


def _detect_secretlint_block(returncode: int, combined_output: str) -> bool:
    """Accurately detect Repomix Secretlint security findings without broad keyword false positives."""
    lower = (combined_output or "").lower()
    # Explicitly clean report from Repomix
    if "no suspicious files" in lower or "0 suspicious file" in lower:
        return False
    # Explicit non-zero suspicious file count reported by Repomix Secretlint
    count_match = _SUSPICIOUS_COUNT_RE.search(lower)
    if count_match and int(count_match.group(1)) > 0:
        return True
    if "suspicious files results" in lower and ("detected" in lower or "found" in lower or returncode != 0):
        return True
    if returncode != 0 and ("secretlint" in lower or "security check found" in lower):
        return True
    return False


def _safe_unlink(path: Path | None) -> None:
    if path is None:
        return
    try:
        if path.exists():
            path.unlink()
    except OSError:
        pass
    _ACTIVE_TMP_FILES.discard(path)


def pack_repo_with_repomix(
    repo_dir: Path,
    tmp_root: Path,
    *,
    mode: str = "dev",
    scope: str = "diff",
    include_patterns: list[str] | None = None,
    extra_ignore_patterns: list[str] | None = None,
    max_context_tokens: int = 500_000,
    allow_compress_in_audit: bool = True,
    secretlint_fail_closed: bool = True,
    timeout_sec: int = 120,
) -> RepomixPackResult:
    """Pack repository into XML with Secretlint Fail-Closed and token-budget guard."""
    ensure_secure_tmp_dir(tmp_root)
    cleanup_stale_tmp_files(tmp_root)

    base_cmd = _resolve_repomix_cmd()
    ignores = list(extra_ignore_patterns or [".env*", "*.pem", "*.key", "secrets.*", "*.sqlite*"])

    def _run_pack(compress: bool) -> tuple[Path, subprocess.CompletedProcess[str]]:
        out_path = tmp_root / f"repomix-{uuid.uuid4().hex[:12]}.xml"
        _ACTIVE_TMP_FILES.add(out_path)
        cmd = [
            *base_cmd,
            str(repo_dir),
            "--style",
            "xml",
            "--output",
            str(out_path),
        ]
        if ignores:
            cmd.extend(["--ignore", ",".join(ignores)])
        if include_patterns:
            cmd.extend(["--include", ",".join(include_patterns)])
        if compress:
            cmd.append("--compress")
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
        return out_path, proc

    xml_path, proc = _run_pack(compress=False)
    combined = f"{proc.stdout}\n{proc.stderr}"

    if secretlint_fail_closed and _detect_secretlint_block(proc.returncode, combined):
        _safe_unlink(xml_path)
        return RepomixPackResult(
            ok=False,
            error_code=ErrorCode.SECRETLINT_BLOCKED,
            error_message="SECRETLINT_BLOCKED: Repomix security check detected potential secrets; upload aborted.",
        )

    if proc.returncode != 0 or not xml_path.exists():
        _safe_unlink(xml_path)
        return RepomixPackResult(
            ok=False,
            error_code=ErrorCode.ENGINE_ERROR,
            error_message=f"Repomix failed (rc={proc.returncode}): {combined.strip()[:400]}",
        )

    tokens = _parse_token_count(combined, xml_path)
    if tokens <= max_context_tokens:
        return RepomixPackResult(ok=True, xml_path=xml_path, token_count=tokens, compressed=False)

    can_compress = (mode == "audit" and scope == "full" and allow_compress_in_audit)
    if can_compress:
        _safe_unlink(xml_path)
        xml_path_c, proc_c = _run_pack(compress=True)
        combined_c = f"{proc_c.stdout}\n{proc_c.stderr}"
        if secretlint_fail_closed and _detect_secretlint_block(proc_c.returncode, combined_c):
            _safe_unlink(xml_path_c)
            return RepomixPackResult(
                ok=False,
                error_code=ErrorCode.SECRETLINT_BLOCKED,
                error_message="SECRETLINT_BLOCKED: Repomix security check detected potential secrets during compressed audit.",
            )
        if proc_c.returncode != 0 or not xml_path_c.exists():
            _safe_unlink(xml_path_c)
            return RepomixPackResult(
                ok=False,
                error_code=ErrorCode.ENGINE_ERROR,
                error_message=f"Repomix --compress failed (rc={proc_c.returncode}): {combined_c.strip()[:400]}",
            )
        tokens_c = _parse_token_count(combined_c, xml_path_c)
        if tokens_c <= max_context_tokens:
            return RepomixPackResult(ok=True, xml_path=xml_path_c, token_count=tokens_c, compressed=True)
        _safe_unlink(xml_path_c)
        return RepomixPackResult(
            ok=False,
            token_count=tokens_c,
            error_code=ErrorCode.CONTEXT_TOO_LARGE,
            error_message=(
                f"Compressed audit context ({tokens_c:,} tokens) still exceeds {max_context_tokens:,} limit. "
                "Narrow --include or explicitly pass --engine remote-mcp."
            ),
        )

    _safe_unlink(xml_path)
    return RepomixPackResult(
        ok=False,
        token_count=tokens,
        error_code=ErrorCode.CONTEXT_TOO_LARGE,
        error_message=(
            f"Context size ({tokens:,} tokens) exceeds {max_context_tokens:,} token soft limit for mode '{mode}'. "
            "Narrow --include scope or explicitly pass --engine remote-mcp."
        ),
    )


def dispatch_via_driver_cmd(
    driver_cmd: str,
    cdp_port: int,
    prompt_path: Path,
    attachments: list[Path],
    *,
    new_chat: bool = True,
    timeout_sec: int = 300,
) -> tuple[bool, str, ErrorCode | None, str]:
    """Invoke a configured local CDP driver CLI via subprocess.

    Expected CLI contract:
      <driver_cmd> --cdp-port <port> --prompt-file <path> [--attach <file> ...] [--new-chat] [--timeout <sec>]
    Exit codes:
      0 -> success (raw response on stdout)
      4 -> NEEDS_HUMAN / AUTH_EXPIRED
      42 -> RATE_LIMITED
    """
    if not driver_cmd.strip():
        return (
            False,
            "",
            ErrorCode.ENGINE_ERROR,
            "No local CDP driver configured. Set local_cdp.driver_cmd in accounts.local.json or AGY_WEB_CDP_DRIVER.",
        )

    cmd = [
        *shlex.split(driver_cmd),
        "--cdp-port",
        str(cdp_port),
        "--prompt-file",
        str(prompt_path),
        "--timeout",
        str(timeout_sec),
    ]
    if new_chat:
        cmd.append("--new-chat")
    for att in attachments:
        cmd.extend(["--attach", str(att)])

    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_sec + 15, check=False)
    except subprocess.TimeoutExpired:
        return False, "", ErrorCode.TRUNCATED_OUTPUT, f"Local CDP driver timed out after {timeout_sec}s"

    combined_err = f"{proc.stdout}\n{proc.stderr}".lower()
    if proc.returncode == 4:
        return False, proc.stdout, ErrorCode.NEEDS_HUMAN, proc.stderr.strip() or "Driver requires human verification"
    if proc.returncode == 42 or any(h in combined_err for h in _RATE_LIMIT_HINTS):
        return False, proc.stdout, ErrorCode.RATE_LIMITED, proc.stderr.strip() or "Gemini Web rate limit hit"
    if proc.returncode != 0:
        return (
            False,
            proc.stdout,
            ErrorCode.ENGINE_ERROR,
            f"Local CDP driver failed (rc={proc.returncode}): {proc.stderr.strip()[:400]}",
        )
    return True, proc.stdout, None, ""


class LocalCDPEngine(WebDispatchEngine):
    name = "local-cdp"

    def __init__(
        self,
        config: dict[str, Any] | None = None,
        *,
        driver_fn: DriverFn | None = None,
    ) -> None:
        cfg = config or {}
        lc = cfg.get("local_cdp", {})
        self.tmp_root = Path(os.path.expanduser(cfg.get("tmp_root", "~/.agy-web-bridge/tmp"))).resolve()
        self.max_context_tokens = int(lc.get("max_context_tokens", 500_000))
        self.allow_compress_in_audit = bool(lc.get("allow_compress_in_audit", True))
        self.secretlint_fail_closed = bool(lc.get("secretlint_fail_closed", True))
        self.upload_timeout_sec = int(lc.get("upload_timeout_sec", 60))
        self.response_timeout_sec = int(lc.get("response_timeout_sec", 300))
        self.extra_ignore_patterns = list(
            lc.get("extra_ignore_patterns", [".env*", "*.pem", "*.key", "secrets.*", "*.sqlite*"])
        )
        self.driver_cmd = str(lc.get("driver_cmd") or os.environ.get("AGY_WEB_CDP_DRIVER", "")).strip()
        self._driver_fn = driver_fn

    def dispatch(
        self,
        account: dict[str, Any],
        task_prompt_path: Path,
        attachments: list[Path],
        repo_dir: Path,
        mode: str = "dev",
        new_chat: bool = True,
        timeout_sec: int = 300,
        *,
        scope: str = "diff",
        include_patterns: list[str] | None = None,
        pack_repo: bool = True,
    ) -> EngineResult:
        packed_xml: Path | None = None
        try:
            all_attachments = list(attachments)
            if pack_repo:
                pack = pack_repo_with_repomix(
                    repo_dir=repo_dir,
                    tmp_root=self.tmp_root,
                    mode=mode,
                    scope=scope,
                    include_patterns=include_patterns,
                    extra_ignore_patterns=self.extra_ignore_patterns,
                    max_context_tokens=self.max_context_tokens,
                    allow_compress_in_audit=self.allow_compress_in_audit,
                    secretlint_fail_closed=self.secretlint_fail_closed,
                )
                if not pack.ok or pack.xml_path is None:
                    return EngineResult(
                        ok=False,
                        error_code=pack.error_code or ErrorCode.ENGINE_ERROR,
                        error_message=pack.error_message,
                    )
                packed_xml = pack.xml_path
                all_attachments.insert(0, packed_xml)

            eff_timeout = min(timeout_sec, self.response_timeout_sec)
            if self._driver_fn is not None:
                ok, raw_text, err_code, err_msg = self._driver_fn(
                    int(account["cdp_port"]),
                    task_prompt_path,
                    all_attachments,
                    new_chat,
                    eff_timeout,
                )
            else:
                ok, raw_text, err_code, err_msg = dispatch_via_driver_cmd(
                    self.driver_cmd,
                    int(account["cdp_port"]),
                    task_prompt_path,
                    all_attachments,
                    new_chat=new_chat,
                    timeout_sec=eff_timeout,
                )

            if not ok:
                return EngineResult(
                    ok=False,
                    raw_text=raw_text,
                    truncated=(err_code == ErrorCode.TRUNCATED_OUTPUT),
                    error_code=err_code or ErrorCode.ENGINE_ERROR,
                    error_message=err_msg,
                )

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
        finally:
            _safe_unlink(packed_xml)
