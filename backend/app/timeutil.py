"""Timestamps are stored as naive UTC and sent out marked as UTC."""

from datetime import datetime, timezone
from typing import Optional


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def to_naive_utc(value: Optional[datetime]) -> Optional[datetime]:
    """Normalise a query parameter so it can be compared with stored values."""
    if value is None or value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def iso(value: Optional[datetime]) -> Optional[str]:
    """ISO 8601 with a ``Z``, so browsers don't read it as local time."""
    if value is None:
        return None
    return to_naive_utc(value).isoformat() + "Z"
