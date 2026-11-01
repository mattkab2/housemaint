"""Date parsing and the two display formats used on the printed forms."""

from __future__ import annotations

import re
from datetime import date, timedelta

_ISO = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})")
_US = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{2}|\d{4})")


def parse_date(text: str, today: date | None = None) -> date:
    """Accept YYYY-MM-DD, MM/DD/YY, MM/DD/YYYY, 'today' or 'yesterday'."""
    today = today or date.today()
    s = text.strip().lower()
    if s in ("today", "t"):
        return today
    if s in ("yesterday", "y"):
        return today - timedelta(days=1)
    if m := _ISO.fullmatch(s):
        return date(int(m[1]), int(m[2]), int(m[3]))
    if m := _US.fullmatch(s):
        return date(int(m[3]) + (2000 if len(m[3]) == 2 else 0), int(m[1]), int(m[2]))
    raise ValueError(f"Unrecognised date {text!r}: use YYYY-MM-DD or MM/DD/YY")


def to_iso(d: date | None) -> str | None:
    """date -> 'YYYY-MM-DD' (None stays None)."""
    return d.isoformat() if d else None


def from_iso(s: str | None) -> date | None:
    """'YYYY-MM-DD' -> date (None or '' gives None)."""
    return date.fromisoformat(s) if s else None


def short(d: date | None) -> str:
    """10/04/26: used in table cells."""
    return d.strftime("%m/%d/%y") if d else ""


def long(d: date | None) -> str:
    """10/04/2026: used in page headers."""
    return d.strftime("%m/%d/%Y") if d else ""
