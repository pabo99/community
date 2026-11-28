"""Structured, secret-safe ``key=value`` worker logging.

Only allow-listed field names are emitted, values are coerced, escaped and
bounded, and no payload/claim token/exception message field exists. Logging
never raises into the worker loop.
"""

from __future__ import annotations

import logging
import re
import unicodedata
import uuid
from enum import Enum
from typing import Final

from app.services.jobs.errors import format_last_error

ALLOWED_FIELDS: Final[tuple[str, ...]] = (
    "worker_id",
    "job_id",
    "job_type",
    "attempt",
    "outcome",
    "error_code",
    "duration_ms",
    "recovered",
    "delay_s",
    "exc_class",
)

EVENTS: Final[frozenset[str]] = frozenset(
    {
        "worker_started",
        "worker_stopping",
        "worker_stopped",
        "job_claimed",
        "job_succeeded",
        "job_failed",
        "job_unknown_type",
        "job_ownership_lost",
        "stale_recovered",
        "db_error",
        "result_not_recorded",
        "no_handlers_registered",
        "definition_without_handler",
    }
)

MAX_VALUE_LENGTH: Final = 200
_TRUNCATION_MARKER: Final = "...[truncated]"
_BARE_RE: Final = re.compile(r"[A-Za-z0-9_.:@/+-]+")
_CONTROL_CATEGORIES: Final = frozenset({"Cc", "Cf", "Zl", "Zp"})


def _escape_char(ch: str) -> str:
    code = ord(ch)
    if ch in ("\\", '"'):
        return "\\" + ch
    if code in (0x7F, 0x85) or unicodedata.category(ch) in _CONTROL_CATEGORIES:
        if code <= 0xFF:
            return f"\\x{code:02x}"
        if code <= 0xFFFF:
            return f"\\u{code:04x}"
        return f"\\U{code:08x}"
    return ch


def encode_value(value: object) -> str:
    """Render a value as a bounded, single-line, safely quoted token."""
    if isinstance(value, Enum):
        value = value.value
    if isinstance(value, bool):
        text = "true" if value else "false"
    elif isinstance(value, float):
        text = f"{value:.3f}"
    elif isinstance(value, int | uuid.UUID):
        text = str(value)
    else:
        try:
            text = str(value)
        except Exception:
            text = "<unprintable>"

    if _BARE_RE.fullmatch(text) and len(text) <= MAX_VALUE_LENGTH:
        return text

    out: list[str] = []
    used = 0
    truncated = False
    for ch in text:
        piece = _escape_char(ch)
        if used + len(piece) > MAX_VALUE_LENGTH:
            truncated = True
            break
        out.append(piece)
        used += len(piece)
    encoded = "".join(out)
    if truncated:
        encoded += _TRUNCATION_MARKER
    return f'"{encoded}"'


def log_event(
    logger: logging.Logger, event: str, level: int = logging.INFO, /, **fields: object
) -> None:
    """Emit ``event=<name> k=v ...`` with allow-listed, encoded fields only."""
    try:
        name = event if event in EVENTS else "invalid_event"
        parts = [f"event={name}"]
        for key in ALLOWED_FIELDS:
            if key not in fields:
                continue
            value = fields[key]
            if value is None:
                continue
            if key == "error_code":
                value = format_last_error(str(value))
            parts.append(f"{key}={encode_value(value)}")
        logger.log(level, " ".join(parts))
    except Exception:  # logging must never break the worker loop
        return
