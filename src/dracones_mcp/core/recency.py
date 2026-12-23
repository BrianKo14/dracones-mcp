"""How old something is, and how much that should count against it.

AI opinion data ages fast: a 2023 poll that matches the query word for word is usually a
worse answer than last month's. Old results aren't hidden, they rank lower and say so.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from typing import Any

FRESH_DAYS = 180  # no penalty up to here
STALE_DAYS = 365  # flagged from here on
_FLOOR = 0.55  # an old exact match still beats a fresh weak one


def parse_day(s: Any) -> date | None:
    """A date from YYYY, YYYY-MM or YYYY-MM-DD… (missing parts = middle of the period)."""
    m = re.match(r"\s*(\d{4})(?:-(\d{1,2}))?(?:-(\d{1,2}))?", str(s or ""))
    if not m:
        return None
    try:
        return date(int(m[1]), int(m[2] or 7), int(m[3] or (15 if m[2] else 1)))
    except ValueError:
        return None


def today() -> date:
    return datetime.now(UTC).date()


def age_days(s: Any) -> int | None:
    d = parse_day(s)
    return max(0, (today() - d).days) if d else None


def weight(s: Any) -> float:
    """1.0 for the last six months, then down to 0.55 at about four years. Undated: 0.85."""
    n = age_days(s)
    if n is None:
        return 0.85
    if n <= FRESH_DAYS:
        return 1.0
    return max(_FLOOR, 1.0 - (n - FRESH_DAYS) / 1300 * (1 - _FLOOR))


def weight_modified(s: Any) -> float:
    """For a "last modified" date: sites re-stamp old pages (Gallup's 2018 polls say December
    2026), so it can count against a page but never makes it as good as a dated fresh one."""
    return min(weight(None), weight(s))


def age_text(s: Any) -> str | None:
    """'2.3 years old' for something stale, else None."""
    n = age_days(s)
    if n is None or n < STALE_DAYS:
        return None
    return f"{n / 365:.1f} years old"


def age_note(s: Any) -> str | None:
    old = age_text(s)
    return old and (f"Published {s}: {old}. Opinion on AI moves fast, so look for a newer wave or study before "
                    "presenting this as current, and give its date when you cite it.")
