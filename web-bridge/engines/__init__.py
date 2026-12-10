"""WebDispatchEngine package for agy-web-bridge (v2.1 Dual-Engine)."""

from .base import (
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
from .local_cdp import LocalCDPEngine
from .remote_mcp import RemoteMCPEngine

__all__ = [
    "AUDIT_BEGIN",
    "AUDIT_END",
    "END_OF_RESPONSE",
    "PATCH_BEGIN",
    "PATCH_END",
    "EngineResult",
    "ErrorCode",
    "LocalCDPEngine",
    "RemoteMCPEngine",
    "WebDispatchEngine",
    "extract_audit_and_validate",
    "extract_patch_and_validate",
]
