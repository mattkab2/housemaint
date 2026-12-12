"""Seasons, approximated as starting on the 21st of Mar/Jun/Sep/Dec.

A season occurrence (e.g. "Fall 2026") is numbered so that consecutive
seasons have consecutive indexes. Winter belongs to the year it starts in,
so "Winter 2026–27" runs from 2026-12-21 to 2027-03-20.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta

ORDER = ("spring", "summer", "fall", "winter")
START = {"spring": (3, 21), "summer": (6, 21), "fall": (9, 21), "winter": (12, 21)}
CODES = {"spring": "Sp", "summer": "Su", "fall": "Fa", "winter": "Wi"}
NAMES = {"spring": "Spring", "summer": "Summer", "fall": "Fall", "winter": "Winter"}
_ALIASES = {**{s: s for s in ORDER}, **{c.lower(): s for s, c in CODES.items()},
            "autumn": "fall", "au": "fall"}


def normalize(name: str) -> str:
    """'Fa', 'autumn', 'FALL' -> 'fall'."""
    try:
        return _ALIASES[name.strip().lower()]
    except KeyError:
        raise ValueError(f"Unknown season {name!r}: use Sp, Su, Fa or Wi") from None


def codes(seasons: Iterable[str]) -> str:
    """['fall', 'spring'] -> 'Fa/Sp' (keeps the order the user entered)."""
    return "/".join(CODES[s] for s in seasons)


@dataclass(frozen=True, order=True)
class Occurrence:
    """One particular season, e.g. Fall 2026."""
    index: int

    @classmethod
    def of(cls, season: str, year: int) -> Occurrence:
        """The occurrence of `season` that starts in `year`."""
        return cls(year * 4 + ORDER.index(season))

    @property
    def season(self) -> str:
        """'spring', 'summer', 'fall' or 'winter'."""
        return ORDER[self.index % 4]

    @property
    def year(self) -> int:
        """The year the season starts in."""
        return self.index // 4

    @property
    def start(self) -> date:
        """First day of the season."""
        return date(self.year, *START[self.season])

    @property
    def end(self) -> date:
        """Last day of the season."""
        return self.next().start - timedelta(days=1)

    def next(self) -> Occurrence:
        """The season after this one."""
        return Occurrence(self.index + 1)

    @property
    def label(self) -> str:
        """'Fall 2026', or 'Winter 2026–27' for a winter."""
        if self.season == "winter":
            return f"Winter {self.year}–{(self.year + 1) % 100:02d}"
        return f"{NAMES[self.season]} {self.year}"


def season_of(d: date) -> Occurrence:
    """The season occurrence that contains `d`."""
    for season in reversed(ORDER):
        if (d.month, d.day) >= START[season]:
            return Occurrence.of(season, d.year)
    return Occurrence.of("winter", d.year - 1)


def next_occurrence(season: str, today: date) -> Occurrence:
    """The occurrence of `season` (any accepted spelling) we're in, or the next one."""
    occ, wanted = season_of(today), normalize(season)
    while occ.season != wanted:
        occ = occ.next()
    return occ


def first_scheduled(start: Occurrence, seasons: Iterable[str]) -> Occurrence | None:
    """The first occurrence at or after `start` whose season is scheduled."""
    wanted = set(seasons)
    return next((Occurrence(start.index + i) for i in range(4)
                 if ORDER[(start.index + i) % 4] in wanted), None)
