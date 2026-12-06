"""Bounded audit ring buffer and structured JSON stderr telemetry."""

from __future__ import annotations

import hashlib
import json
import logging
import sys
import threading
from collections import deque
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any


def hash_params(params: dict[str, Any]) -> str:
    """Compute a deterministic SHA-256 digest of parameters without logging raw prompts."""
    canonical = json.dumps(params, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class AuditEntry:
    """Single bounded audit record stored without raw prompts or PII."""

    timestamp_utc: str
    tool_name: str
    mode: str
    model_id: str | None
    cost_usd: str
    outcome: str
    params_sha256: str
    detail: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize audit record to JSON-compatible dictionary."""
        return asdict(self)


def _build_stderr_logger() -> logging.Logger:
    logger = logging.getLogger("claude_bedrock_mcp_server.audit")
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False
    return logger


class AuditLogger:
    """Bounded in-memory audit ring buffer paired with structured JSON stderr output."""

    def __init__(self, *, max_entries: int = 1000) -> None:
        if max_entries < 1:
            raise ValueError("max_entries must be >= 1")
        self._buffer: deque[AuditEntry] = deque(maxlen=max_entries)
        self._lock = threading.Lock()
        self._logger = _build_stderr_logger()

    def record(
        self,
        *,
        tool_name: str,
        mode: str,
        model_id: str | None,
        cost_usd: Decimal,
        outcome: str,
        params: dict[str, Any],
        detail: str | None = None,
    ) -> AuditEntry:
        """Append an audit entry to the bounded ring buffer and emit structured JSON."""
        entry = AuditEntry(
            timestamp_utc=datetime.now(timezone.utc).isoformat(),
            tool_name=tool_name,
            mode=mode,
            model_id=model_id,
            cost_usd=str(cost_usd),
            outcome=outcome,
            params_sha256=hash_params(params),
            detail=detail,
        )
        with self._lock:
            self._buffer.append(entry)
        self._logger.info(json.dumps(entry.to_dict(), sort_keys=True))
        return entry

    def recent(self, limit: int = 20) -> list[dict[str, Any]]:
        """Return up to `limit` most recent audit entries (newest first)."""
        if limit < 1:
            return []
        with self._lock:
            items = list(self._buffer)
        return [entry.to_dict() for entry in reversed(items[-limit:])]

    def __len__(self) -> int:
        with self._lock:
            return len(self._buffer)
