"""Unified WebDispatchEngine interface, error codes, and strict Sentinel parsers."""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

# Primary HTML/Markdown-safe sentinels (Gemini Web strips <TAG> as HTML and ==text== as <mark>)
PATCH_BEGIN = "[[PATCH_BEGIN]]"
PATCH_END = "[[PATCH_END]]"
AUDIT_BEGIN = "[[AUDIT_JSON_BEGIN]]"
AUDIT_END = "[[AUDIT_JSON_END]]"
END_OF_RESPONSE = "[[END_OF_RESPONSE]]"

_PATCH_BEGIN_MARKERS = (PATCH_BEGIN, "===PATCH_BEGIN===", "=PATCH_BEGIN=", "<<<PATCH_BEGIN>>>")
_PATCH_END_MARKERS = (PATCH_END, "===PATCH_END===", "=PATCH_END=", "<<<PATCH_END>>>")
_AUDIT_BEGIN_MARKERS = (AUDIT_BEGIN, "===AUDIT_JSON_BEGIN===", "=AUDIT_JSON_BEGIN=", "<<<AUDIT_JSON_BEGIN>>>")
_AUDIT_END_MARKERS = (AUDIT_END, "===AUDIT_JSON_END===", "=AUDIT_JSON_END=", "<<<AUDIT_JSON_END>>>")
_END_MARKERS = (END_OF_RESPONSE, "===END_OF_RESPONSE===", "=END_OF_RESPONSE=", "<<<END_OF_RESPONSE>>>")


class ErrorCode(str, Enum):
    RATE_LIMITED = "RATE_LIMITED"
    AUTH_EXPIRED = "AUTH_EXPIRED"
    NEEDS_HUMAN = "NEEDS_HUMAN"
    UPLOAD_FAILED = "UPLOAD_FAILED"
    TRUNCATED_OUTPUT = "TRUNCATED_OUTPUT"
    SECRETLINT_BLOCKED = "SECRETLINT_BLOCKED"
    CONTEXT_TOO_LARGE = "CONTEXT_TOO_LARGE"
    ENGINE_ERROR = "ENGINE_ERROR"


@dataclass
class EngineResult:
    ok: bool
    raw_text: str = ""
    unified_diff: str | None = None
    audit_report: dict[str, Any] | None = None
    truncated: bool = False
    error_code: ErrorCode | None = None
    error_message: str = ""


def _find_first(text: str, markers: tuple[str, ...], start_pos: int = 0) -> tuple[int, str]:
    for m in markers:
        idx = text.find(m, start_pos)
        if idx != -1:
            return idx, m
    return -1, ""


def extract_patch_and_validate(raw_text: str) -> tuple[str | None, bool, str]:
    """Extract unified diff strictly between PATCH_BEGIN and PATCH_END.

    Returns (diff_text, truncated, error_message).
    """
    end_idx, _ = _find_first(raw_text, _END_MARKERS)
    if end_idx == -1:
        return None, True, f"Missing terminal sentinel {END_OF_RESPONSE}"

    start, start_m = _find_first(raw_text, _PATCH_BEGIN_MARKERS)
    end, _ = _find_first(raw_text, _PATCH_END_MARKERS, start + len(start_m)) if start != -1 else (-1, "")
    if start == -1 or end == -1:
        return None, True, f"Missing or unpaired {PATCH_BEGIN}/{PATCH_END} markers"

    body = raw_text[start + len(start_m) : end].strip()
    # Strip optional markdown code fences or UI language header ("diff\n") inside sentinel block
    body = re.sub(r"^```(?:diff|patch)?\s*\n", "", body)
    body = re.sub(r"\n```\s*$", "", body)
    body = re.sub(r"^(?:diff|patch)\s*\n(?=---\s)", "", body, flags=re.IGNORECASE)
    # Remove zero-width spaces sometimes injected by rich-text renderers
    body = body.replace("\u200b", "").strip()
    if not body:
        return None, False, "Empty patch block between sentinels"
    return body + "\n", False, ""


def extract_audit_and_validate(raw_text: str) -> tuple[dict[str, Any] | None, str | None, bool, str]:
    """Extract structured audit JSON (and optional patch) with truncation checks."""
    end_idx, _ = _find_first(raw_text, _END_MARKERS)
    if end_idx == -1:
        return None, None, True, f"Missing terminal sentinel {END_OF_RESPONSE}"

    start, start_m = _find_first(raw_text, _AUDIT_BEGIN_MARKERS)
    end, _ = _find_first(raw_text, _AUDIT_END_MARKERS, start + len(start_m)) if start != -1 else (-1, "")
    if start == -1 or end == -1:
        return None, None, True, f"Missing or unpaired {AUDIT_BEGIN}/{AUDIT_END} markers"

    json_body = raw_text[start + len(start_m) : end].strip()
    json_body = re.sub(r"^```(?:json)?\s*\n", "", json_body)
    json_body = re.sub(r"\n```\s*$", "", json_body)
    json_body = re.sub(r"^json\s*\n(?=\{)", "", json_body, flags=re.IGNORECASE)
    json_body = json_body.replace("\u200b", "").strip()
    try:
        report = json.loads(json_body)
    except json.JSONDecodeError as exc:
        return None, None, False, f"Invalid audit JSON: {exc}"

    patch_text: str | None = None
    p_start, _ = _find_first(raw_text, _PATCH_BEGIN_MARKERS)
    p_end, _ = _find_first(raw_text, _PATCH_END_MARKERS)
    if p_start != -1 and p_end != -1:
        patch_text, _, _ = extract_patch_and_validate(raw_text)
    return report, patch_text, False, ""


class WebDispatchEngine(ABC):
    name: str = "base"

    @abstractmethod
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
        """Send task prompt and optional attachments to Gemini Web and return parsed result."""
