"""How a recurring (P) item repeats.

Four kinds of schedule, stored under an item's "schedule" key:

    {"type": "seasonal", "seasons": ["fall", "spring"]}
    {"type": "interval", "every": 90, "unit": "days", "first_due": "2026-11-01"}
    {"type": "annual",   "month": 4, "day": 1}
    {"type": "as_needed"}

The first three may add "notice_days": 28 to be listed earlier than usual.

Each schedule produces a sequence of *rounds*. A round has
    opens     the date from which it is listed on reports
    deadline  after this date it is overdue

Seasonal rounds open when the season starts (or notice_days before it) and
are overdue once the season ends. Date-based rounds (interval, annual) have a
due date; they open one report period before it, or notice_days before it if
that is longer, and are overdue once the due date has passed.

A completion (or a skip) always closes the round that is open at the time,
even if it happens during the notice period. The next round is then:
    seasonal  the next scheduled season after both the completion's season
              and the closed round's season
    interval  completion date + interval
    annual    the first anniversary after both the completion and the closed
              round's due date

An as-needed task has no calendar. A round opens when work starts (its status
is set to scheduling or in progress) and has no deadline, so it is never
overdue; once it is done, nothing opens until the next time it's needed.
Recording a completion with no round open counts as a round done that day.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, replace
from datetime import date, timedelta

from . import seasons as S
from .dates import from_iso, long, to_iso

UNITS = {"days": "d", "weeks": "w", "months": "mo", "years": "yr"}
_UNIT_ALIASES = {
    "d": "days", "day": "days", "days": "days",
    "w": "weeks", "wk": "weeks", "week": "weeks", "weeks": "weeks",
    "m": "months", "mo": "months", "mon": "months", "month": "months", "months": "months",
    "y": "years", "yr": "years", "year": "years", "years": "years",
}
_AMOUNT_RE = re.compile(r"^\s*(\d+)\s*([a-zA-Z]+)\s*$")
NEVER = date.max  # deadline of an as-needed round


def add_months(d: date, n: int) -> date:
    """`d` plus `n` months, clamping the day (Jan 31 + 1 month = Feb 28)."""
    m = d.month - 1 + n
    return _clamped(d.year + m // 12, m % 12 + 1, d.day)


def _clamped(year: int, month: int, day: int) -> date:
    """date(year, month, day), moving day 29-31 back to the month's last day."""
    return date(year, month, min(day, calendar.monthrange(year, month)[1]))


def _amount(text: str) -> tuple[int, str]:
    """'90d' -> (90, 'days'); raises ValueError for anything unreadable."""
    m = _AMOUNT_RE.match(text)
    unit = _UNIT_ALIASES.get(m[2].lower()) if m else None
    if m is None or unit is None:
        raise ValueError(f"Can't read {text!r}: try 21d, 4w, 3mo or 1y")
    return int(m[1]), unit


def parse_days(text: str) -> int:
    """'28d', '4w', '1mo' (= 30 days) or a bare number of days."""
    if text.strip().isdigit():
        return int(text)
    n, unit = _amount(text)
    if unit == "years":
        raise ValueError(f"Can't read {text!r} as a notice: try 21d, 4w or 1mo")
    return n * {"days": 1, "weeks": 7, "months": 30}[unit]


def describe_days(n: int) -> str:
    """28 -> '4 weeks', 10 -> '10 days'."""
    n, unit = (n // 7, "week") if n % 7 == 0 else (n, "day")
    return f"{n} {unit}{'s' if n != 1 else ''}"


@dataclass(frozen=True)
class Round:
    """One occurrence of a recurring task."""
    label: str                       # "Fall 2026", "Due 10/25/2026" or "Needed 10/09/2026"
    opens: date
    deadline: date
    due: date | None = None          # date-based rounds only
    starts: date | None = None       # seasonal rounds: first day of the season
    occ: S.Occurrence | None = None  # seasonal rounds: which season

    @property
    def open_ended(self) -> bool:
        """An as-needed round: no deadline, open until it's done."""
        return self.deadline == NEVER

    def short_status(self, on: date) -> str:
        """What Evolution says on report date `on` for a round with nothing done yet."""
        if self.open_ended:
            return "Needed"
        if self.starts and on < self.starts:
            return f"Starts {self.starts:%m/%d}"
        return f"Due {self.due:%m/%d}" if self.due else "Due"

    def with_grace(self, on: date, lead: int) -> Round:
        """Not overdue until at least one report period (`lead` days) after `on`."""
        deadline = max(self.deadline, on + timedelta(days=lead))
        return replace(self, deadline=deadline, due=deadline if self.due else None)

    def postponed(self, until: date, lead: int) -> Round:
        """The same round, held back until `until`, with a report period of grace after it."""
        return replace(self.with_grace(until, lead), opens=until, starts=None)


class Schedule:
    """Base class. Subclasses set `kind`, `code` (summary table), `text`
    (sheet) and `spec` (JSON), and produce rounds."""
    kind = code = text = ""
    spec: dict  # set by each subclass's __init__
    notice = 0  # extra days of notice

    def first_round(self, start: date, lead: int) -> Round | None:
        """The round that is due first for a task tracked from `start`."""
        raise NotImplementedError

    def next_round(self, completed: date, lead: int, closed: Round | None = None) -> Round | None:
        """The round after `closed`, which was completed (or skipped) on `completed`."""
        raise NotImplementedError

    def on_demand(self, when: date) -> Round | None:
        """The round an as-needed task opens when work starts on `when`
        (None for the calendar schedules, whose rounds open by date)."""
        return None

    def describe(self) -> str:
        """Long form for the sheet, e.g. 'Fall, Spring (listed 4 weeks early)'."""
        return f"{self.text} (listed {describe_days(self.notice)} early)" if self.notice else self.text

    def to_dict(self) -> dict:
        """JSON form, as stored in the item file."""
        return {**self.spec, "notice_days": self.notice} if self.notice else dict(self.spec)

    def with_notice(self, days: int) -> Schedule:
        """Set the extra notice in days (0 for normal notice); returns self."""
        if days < 0:
            raise ValueError("Notice can't be negative")
        self.notice = days
        return self

    @staticmethod
    def load(d: dict) -> Schedule:
        """from_dict for a stored schedule that must be there (a "rescheduled" event's)."""
        if (s := Schedule.from_dict(d)) is None:
            raise ValueError("the schedule is empty")
        return s

    @staticmethod
    def from_dict(d: dict | None) -> Schedule | None:
        """Inverse of to_dict. A dict without "type" is an older seasonal schedule."""
        if not d:
            return None
        kind = d.get("type") or ("seasonal" if "seasons" in d else None)
        if kind == "seasonal":
            s: Schedule = Seasonal(list(d.get("seasons", [])))
        elif kind == "interval":
            s = Interval(int(d["every"]), d.get("unit", "days"), from_iso(d.get("first_due")))
        elif kind == "annual":
            s = Annual(int(d["month"]), int(d["day"]))
        elif kind == "as_needed":
            s = AsNeeded()
        else:
            raise ValueError(f"Unknown schedule type {kind!r}: use seasonal, interval, annual or as_needed")
        return s.with_notice(int(d.get("notice_days", 0)))


class Seasonal(Schedule):
    """Once in each listed season."""
    kind = "seasonal"

    def __init__(self, seasons: list[str]):
        """`seasons` in any accepted spelling ('Fa', 'fall', 'autumn')."""
        self.seasons = [S.normalize(s) for s in seasons]
        if not self.seasons:
            raise ValueError("A seasonal schedule needs at least one season")
        self.code = S.codes(self.seasons)
        self.text = ", ".join(S.NAMES[s] for s in self.seasons)
        self.spec = {"type": "seasonal", "seasons": self.seasons}

    def _round(self, occ: S.Occurrence | None) -> Round | None:
        """The round for one season occurrence."""
        if occ is None:
            return None
        return Round(occ.label, occ.start - timedelta(days=self.notice), occ.end,
                     starts=occ.start, occ=occ)

    def first_round(self, start, lead):
        """The scheduled season containing `start`, or the next one."""
        return self._round(S.first_scheduled(S.season_of(start), self.seasons))

    def next_round(self, completed, lead, closed=None):
        """The next scheduled season after the completion's (or, if it was done
        early in the notice period, after the closed round's)."""
        base = S.season_of(completed)
        if closed is not None and closed.occ is not None and closed.occ > base:
            base = closed.occ
        return self._round(S.first_scheduled(base.next(), self.seasons))


class _Dated(Schedule):
    """Shared by schedules whose rounds have a due date."""

    def _round(self, due: date, lead: int) -> Round:
        """The round due on `due`."""
        return Round(f"Due {long(due)}", due - timedelta(days=max(lead, self.notice)), due, due)


class Interval(_Dated):
    """Every N days/weeks/months/years, counted from the last completion."""
    kind = "interval"

    def __init__(self, every: int, unit: str = "days", first_due: date | None = None):
        """Every `every` `unit`s; the first round is due on `first_due` (default: when tracking starts)."""
        if every < 1:
            raise ValueError("An interval must be at least 1")
        try:
            self.unit = _UNIT_ALIASES[unit.lower()]
        except KeyError:
            raise ValueError(f"Unknown interval unit {unit!r}: use days, weeks, months or years") from None
        self.every, self.first_due = every, first_due
        self.code = f"Every {every}{UNITS[self.unit]}"
        self.text = f"Every {every} {self.unit[:-1] if every == 1 else self.unit}"
        self.spec = {"type": "interval", "every": every, "unit": self.unit}
        if first_due:
            self.spec["first_due"] = to_iso(first_due)

    @classmethod
    def parse(cls, text: str, first_due: date | None = None) -> Interval:
        """'90d', '2 weeks', '3mo', '1y'."""
        return cls(*_amount(text), first_due)

    def add(self, d: date) -> date:
        """`d` plus one interval."""
        if self.unit in ("days", "weeks"):
            return d + timedelta(**{self.unit: self.every})
        return add_months(d, self.every * (12 if self.unit == "years" else 1))

    def first_round(self, start, lead):
        """Due on `first_due` if given, otherwise straight away."""
        return self._round(self.first_due or start, lead)

    def next_round(self, completed, lead, closed=None):
        """One interval after the completion."""
        return self._round(self.add(completed), lead)


class Annual(_Dated):
    """Once a year, due on a fixed date."""
    kind = "annual"

    def __init__(self, month: int, day: int):
        """Due each year on month/day (Feb 29 falls back to Feb 28)."""
        _clamped(2024, month, day)  # validates (2024 allows Feb 29)
        self.month, self.day = month, day
        self.code = f"Yearly {month:02d}/{day:02d}"
        self.text = f"Every year, due {calendar.month_name[month]} {day}"
        self.spec = {"type": "annual", "month": month, "day": day}

    @classmethod
    def parse(cls, text: str) -> Annual:
        """'04/01' or '4-1'."""
        m = re.fullmatch(r"\s*(\d{1,2})[/-](\d{1,2})\s*", text)
        if not m:
            raise ValueError(f"Can't read date {text!r}: use MM/DD, e.g. 04/01")
        return cls(int(m[1]), int(m[2]))

    def _due_after(self, d: date) -> date:
        """The first due date strictly after `d`."""
        due = _clamped(d.year, self.month, self.day)
        return due if due > d else _clamped(d.year + 1, self.month, self.day)

    def first_round(self, start, lead):
        """The first due date on or after `start`."""
        return self._round(self._due_after(start - timedelta(days=1)), lead)

    def next_round(self, completed, lead, closed=None):
        """The first due date after both the completion and the closed round's due
        date; without a closed round, more than the notice period after the completion."""
        if closed is not None and closed.due is not None:
            anchor = max(completed, closed.due)
        else:
            anchor = completed + timedelta(days=max(lead, self.notice))
        return self._round(self._due_after(anchor), lead)


class AsNeeded(Schedule):
    """No calendar: listed while work is underway, until it's done."""
    kind, code, text = "as_needed", "As Needed", "As needed"

    def __init__(self) -> None:
        self.spec = {"type": "as_needed"}

    def first_round(self, start, lead):
        """Nothing is due until the task is needed."""
        return

    def next_round(self, completed, lead, closed=None):
        """Nothing is due until the task is needed again."""
        return

    def on_demand(self, when):
        """A round with no deadline, opening on `when`."""
        return Round(f"Needed {long(when)}", when, NEVER)

    def with_notice(self, days):
        """As-needed tasks have no notice: they're listed once work starts."""
        if days:
            raise ValueError("An as-needed task has no notice: it's listed once work on it starts")
        return self


def parse_cli(seasons: str | None, every: str | None, annually: str | None,
              first_due: date | None = None, notice: str | None = None,
              as_needed: bool = False) -> Schedule:
    """Build a schedule from the --seasons / --every / --annually / --as-needed / --notice options."""
    if len([x for x in (seasons, every, annually, as_needed) if x]) != 1:
        raise ValueError("Give exactly one of --seasons, --every, --annually or --as-needed")
    if as_needed:
        sched: Schedule = AsNeeded()
    elif seasons:
        sched = Seasonal([s for s in re.split(r"[,/ ]+", seasons) if s])
    elif every:
        sched = Interval.parse(every, first_due)
    else:
        assert annually is not None  # exactly one option, checked above
        sched = Annual.parse(annually)
    return sched.with_notice(parse_days(notice) if notice else 0)
