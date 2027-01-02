"""Input validation helpers for session IDs and correlation headers."""

from __future__ import annotations

import re
from typing import Optional

SESSION_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}\Z")
HEADER_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}\Z")


def is_valid_session_id(session_id: object) -> bool:
    """Return True strictly for safe, bounded session identifiers without path traversal."""
    if not isinstance(session_id, str):
        return False
    if SESSION_ID_RE.fullmatch(session_id) is None:
        return False
    if session_id == "." or ".." in session_id:
        return False
    return True


def sanitize_header_id(value: Optional[str]) -> Optional[str]:
    """Return `value` only if it matches safe bounded ASCII correlation-header syntax."""
    if not isinstance(value, str):
        return None
    if HEADER_ID_RE.fullmatch(value) is None:
        return None
    return value
