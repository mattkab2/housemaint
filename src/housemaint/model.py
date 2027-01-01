"""Items, their log, their history and their enclosures.

One item is stored as one JSON file, e.g. items/Q003.json:

    {
      "id": "Q003",
      "title": "Garden Shed Power",
      "origin": "2026-06-07",
      "schedule": null,                       # P items only, see schedule.py
      "comments": "free text, rewritten each period",
      "next_steps": "free text, rewritten each period",
      "procedure": "standing steps, one per line; see procedure_blocks",
      "reference": "standing notes: part numbers, sizes, contractor contacts",
      "enclosures": [{"title": "...", "file": "Q003/receipt.pdf", "added": "2026-07-16"}],
      "consumables": [{"name": "Furnace filter", "part": "16x25x1 MERV 8",
                       "seasons": ["fall"]}],  # P items, optional; seasons optional
      "related": ["P-EXTR01"],                # linked items, optional (both link each other)
      "severity": "hazard", "source": "...",  # D items only
      "log": [{"date": "2026-06-07", "entry": "Planned a circuit to the garden shed"}],
      "history": [{"date": "2026-10-04", "event": "completed"}]
    }

`comments` and `next_steps` describe the current period; `procedure` and
`reference` stay the same from period to period. `consumables` lists what an
ongoing task replaces (filters, water panels); those tasks are reported to
Home Assistant (see ha.py). A seasonal task's part may list its own seasons,
among the task's: it is due only in those rounds (a yearly water panel in a
spring-and-fall filter task). Without them it's due every round. A part with
`"if_needed": true` (a spare bulb) is never due: it counts as replaced only when
a completion or a replacement says so. `related` lists the items this one
is linked to; a link is always recorded on both items (see actions.link).
A defect (D item) has a `severity` (hazard, major or minor) and optionally
a `source` saying how it was found; it never appears on the biweekly report.
`log` is the human-written log printed on the sheet. `history` holds the
machine events (completed, renamed, status, ...) that, together with the log,
drive the Evolution column. Both are append-only, except for corrections,
which edit an entry in place and leave a "corrected" note in the history.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from . import seasons as S
from .dates import from_iso, short, to_iso
from .schedule import Schedule, Seasonal

# R, Q and D items: the letter and a number (R001). Ongoing (P) items: "P-", a
# four-letter type and a number within that type (P-HVAC01), so tasks of one
# type sort together.
ID_RE = re.compile(r"^(?:([RQD])(\d{3,})|P-([A-Z]{4})(\d{2,}))$")

# The types of ongoing task; config.json's "ongoing_types" can replace them.
ONGOING_TYPES = {
    "APPL": "Appliances", "ELEC": "Electrical", "EXTR": "Exterior", "HVAC": "Heating & cooling",
    "INTR": "Interior", "PLMB": "Plumbing", "SAFE": "Safety", "YARD": "Yard & grounds",
}


def make_id(prefix: str, number: int, type_code: str = "") -> str:
    """('R', 7) -> 'R007'; ('P', 3, 'HVAC') -> 'P-HVAC03'."""
    return f"P-{type_code}{number:02d}" if prefix == "P" else f"{prefix}{number:03d}"


@dataclass(frozen=True)
class Category:
    """One of the four item categories."""
    prefix: str
    name: str             # section heading on the summary page
    last_column: str      # heading of the fourth column (see Item.last_cell)
    biweekly: bool = True  # listed on the biweekly report (defects aren't)


CATEGORIES = {
    "R": Category("R", "Corrective Maintenance", "Origin Date"),
    "Q": Category("Q", "Proactive Maintenance", "Origin Date"),
    "P": Category("P", "Ongoing Maintenance", "Scheduling"),
    "D": Category("D", "Defects", "Severity", biweekly=False),
}

_CATEGORY_ALIASES = {
    "r": "R", "corrective": "R", "repair": "R", "repairs": "R",
    "q": "Q", "proactive": "Q", "improvement": "Q", "improvements": "Q",
    "p": "P", "ongoing": "P", "preventative": "P", "preventive": "P", "seasonal": "P",
    "d": "D", "defect": "D", "defects": "D",
}

# A defect's severity, most serious first (the Defects report sorts by it).
SEVERITIES = {"hazard": "Hazard", "major": "Major", "minor": "Minor"}


def category_prefix(name: str) -> str:
    """'corrective', 'r', 'improvements', ... -> 'R' / 'Q' / 'P' / 'D'."""
    try:
        return _CATEGORY_ALIASES[name.strip().lower()]
    except KeyError:
        raise ValueError(
            f"Unknown category {name!r}: use R (corrective), Q (proactive), P (ongoing) or D (defect)"
        ) from None


def normalize_severity(text: str) -> str:
    """'Hazard', ' MINOR ' -> 'hazard', 'minor'."""
    key = text.strip().lower()
    if key not in SEVERITIES:
        raise ValueError(f"Unknown severity {text!r}: use hazard, major or minor")
    return key


# Statuses a recurring (P) task can have during its current round.
CYCLE_STATUSES = {"scheduling": "Scheduling", "in_progress": "In Progress"}

# Machine events kept in an item's history.
#   created     the item was added to the tracker after its origin date; it is
#               listed (as "Created") from this date rather than from its origin
#   completed   item done (R/Q: closes it; D: closed; P: closes the current round);
#               optional {"result": "one-line outcome"} (P: for the past-rounds
#               table; D: the closing note on the Defects report);
#               P items with consumables, optional {"parts": {name: "YYYY-MM-DD"
#               or "skipped"}}: which parts were replaced (and when) or skipped.
#               Without it, every part due in the round counts as replaced that day
#   replaced    P only: parts replaced between rounds; {"parts": [names]}.
#               Doesn't affect the report
#   cancelled   item withdrawn without being done
#   reopened    undoes the most recent completed/cancelled (P: or skipped)
#   renamed     title changed; {"from": old title}
#   status      P round status; {"status": "scheduling" | "in_progress"}
#   updated     comments, next steps, procedure, reference, enclosures,
#               severity or source edited; {"field": name}
#   imported    carried over from the LibreOffice system; {"evolution": label}
#   skipped     P only: closes the current round without doing it; optional {"result": reason}
#   deferred    off the report indefinitely (P items stop repeating) until resumed
#   delayed     off the report until a date; {"until": "YYYY-MM-DD"}
#               (P items: the current round is held back until then)
#   resumed     ends a deferral or delay
#   corrected   a record was fixed; {"what": description}. Doesn't affect the report.
#   renumbered  P only: the ID changed (a new type, or the switch to typed IDs);
#               {"from": old ID}. The old ID still finds the item.
#   rescheduled P only: schedule changed; {"from": old schedule, "to": new schedule}.
#               Rounds closed before it keep their labels; the open round is
#               recalculated from the last completion under the new schedule.
#   linked      linked to another item; {"item": its ID}. Doesn't affect the report.
#   unlinked    a link removed; {"item": its ID}. Doesn't affect the report.
# Any event may also carry {"by": name} for who made the change.
EVENTS = {"created", "completed", "cancelled", "reopened", "renamed", "status", "updated", "imported",
          "skipped", "deferred", "delayed", "resumed", "corrected", "rescheduled", "renumbered",
          "linked", "unlinked", "replaced"}


def normalize_status(text: str) -> str:
    """'in-progress', 'In Progress' -> 'in_progress'."""
    key = text.strip().lower().replace("-", "_").replace(" ", "_")
    if key not in CYCLE_STATUSES:
        raise ValueError(f"Unknown status {text!r}: use scheduling or in-progress")
    return key


def normalize_pages(text: str) -> str:
    """Which pages of an enclosure print, as stored: "" for all, "none", or
    pages and ranges as pdfpages takes them ('1-3, 7' -> '1-3,7')."""
    key = "".join(text.split()).lower()
    if key in ("", "all", "none"):
        return "" if key == "all" else key
    for part in key.split(","):
        m = re.fullmatch(r"([1-9][0-9]*)(?:-([1-9][0-9]*))?", part)
        if not m or (m[2] and int(m[2]) < int(m[1])):
            raise ValueError(f"Can't read the pages to print {text!r}: use all, none or a range such as 1-24")
    return key


def _md(d: date | None) -> str:
    """Date as shown in correction notes."""
    return f"{d:%m/%d/%y}" if d else "(none)"


@dataclass
class LogEntry:
    """One line of the human-written log, and optionally who wrote it."""
    date: date
    entry: str
    by: str | None = None

    def to_dict(self) -> dict:
        """JSON form ("by" only when known)."""
        d = {"date": to_iso(self.date), "entry": self.entry}
        return {**d, "by": self.by} if self.by else d

    @classmethod
    def from_dict(cls, d: dict) -> LogEntry:
        """Inverse of to_dict."""
        return cls(date.fromisoformat(d["date"]), d["entry"], d.get("by"))


@dataclass
class Event:
    """One machine event in an item's history; `data` holds its extra fields."""
    date: date
    event: str
    data: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Reject unknown event names."""
        if self.event not in EVENTS:
            raise ValueError(f"Unknown history event {self.event!r}")

    def to_dict(self) -> dict:
        """JSON form, with `data` flattened in."""
        return {"date": to_iso(self.date), "event": self.event, **self.data}

    @classmethod
    def from_dict(cls, d: dict) -> Event:
        """Inverse of to_dict."""
        rest = {k: v for k, v in d.items() if k not in ("date", "event")}
        return cls(date.fromisoformat(d["date"]), d["event"], rest)


@dataclass
class Enclosure:
    """A file attached to an item."""
    title: str
    file: str                 # path relative to the data folder's enclosures/
    added: date | None = None
    pages: str = ""           # pages to print: "" (all), "none" or a range such as "1-24"

    def __post_init__(self) -> None:
        """Validate the pages, which go into the LaTeX as they are."""
        self.pages = normalize_pages(self.pages)

    def to_dict(self) -> dict:
        """JSON form ("pages" only when not all of them)."""
        d = {"title": self.title, "file": self.file, "added": to_iso(self.added)}
        return {**d, "pages": self.pages} if self.pages else d

    @classmethod
    def from_dict(cls, d: dict) -> Enclosure:
        """Inverse of to_dict."""
        return cls(d["title"], d["file"], from_iso(d.get("added")), d.get("pages", ""))


# The item's free-text sections, with the labels the sheet and web page use.
TEXT_FIELDS = {"comments": "Comments", "next_steps": "Next steps",
               "procedure": "Procedure", "reference": "Reference"}


# A procedure line that starts a block, and what a step may start with that isn't printed.
_BLOCK_RE = re.compile(r"^\s*##(?!#)\s*(.*\S)")
_STEP_PREFIX = re.compile(r"^\s*(?:[-*•]|\[\s?\]|\d+[.)])\s*")


@dataclass
class Block:
    """Steps of a procedure that belong together, under an optional heading."""
    heading: str = ""
    first: int = 1            # the first step's number; steps are numbered through the procedure
    steps: list[str] = field(default_factory=list)

    @property
    def optional(self) -> bool:
        """Done only when needed ("## If needed: Replace a bulb")?"""
        return re.match(r"if needed\b", self.heading, re.IGNORECASE) is not None


def procedure_blocks(text: str) -> list[Block]:
    """A procedure's blocks: one step per non-blank line, without its leading
    bullet, [ ] or number; a "## Heading" line starts a new block."""
    blocks, count = [Block()], 0
    for line in filter(str.strip, text.splitlines()):
        if m := _BLOCK_RE.match(line):
            blocks.append(Block(m[1], count + 1))
        elif step := _STEP_PREFIX.sub("", line).strip():
            blocks[-1].steps.append(step)
            count += 1
    return [b for b in blocks if b.heading or b.steps]


def parse_consumables(text: str) -> list[dict]:
    """Consumables from lines like "Furnace filter: 16x25x1 MERV 8 @ Fall" (the
    part after the colon and the seasons, or "if needed", after the @ are optional)."""
    found = []
    for line in text.splitlines():
        line, _, seasons = line.partition("@")
        name, _, part = line.partition(":")
        if name.strip():
            c: dict[str, Any] = {"name": name.strip(), "part": part.strip()}
            if seasons.strip().lower() == "if needed":
                c["if_needed"] = True
            elif seasons.strip():
                c["seasons"] = [S.normalize(x) for x in re.split(r"[,/]", seasons) if x.strip()]
            found.append(c)
    names = [c["name"] for c in found]
    if len(set(names)) != len(names):
        raise ValueError("Give each consumable a different name")
    return found


@dataclass
class Item:
    """A maintenance item: R (corrective), Q (proactive), P (ongoing) or D (defect)."""
    id: str
    title: str
    origin: date | None = None
    schedule: Schedule | None = None
    comments: str = ""
    next_steps: str = ""
    procedure: str = ""
    reference: str = ""
    enclosures: list[Enclosure] = field(default_factory=list)
    consumables: list[dict] = field(default_factory=list)  # [{"name": ..., "part": ...}]
    related: list[str] = field(default_factory=list)       # IDs of linked items
    severity: str = ""                                     # D items: a SEVERITIES key
    source: str = ""                                       # D items: how it was found
    log: list[LogEntry] = field(default_factory=list)
    history: list[Event] = field(default_factory=list)

    def __post_init__(self) -> None:
        """Validate the ID and title, that only P items have a schedule, and
        that defects, and only they, have a severity."""
        if not ID_RE.match(self.id):
            raise ValueError(f"Bad item ID {self.id!r}: expected R001, Q001, D001 or P-HVAC01")
        if not self.title or not self.title.strip():
            raise ValueError(f"{self.id}: title is empty")
        if self.recurring != (self.schedule is not None):
            raise ValueError(f"{self.id}: ongoing (P) items need a schedule, and only they have one")
        if self.schedule:
            self._check_part_seasons(self.schedule)
        if self.defect and self.severity not in SEVERITIES:
            raise ValueError(f"{self.id}: a defect needs a severity (hazard, major or minor)")
        if not self.defect and (self.severity or self.source):
            raise ValueError(f"{self.id}: only defects (D items) have a severity and source")

    # -- identity ---------------------------------------------------------
    @property
    def prefix(self) -> str:
        """'R', 'Q', 'P' or 'D'."""
        return self.id[0]

    @property
    def type_code(self) -> str:
        """P items: the four-letter type ('HVAC'); '' for the others."""
        return self.id[2:6] if self.recurring else ""

    @property
    def number(self) -> int:
        """The numeric part of the ID (within its type for P items)."""
        return int(self.id[6:] if self.recurring else self.id[1:])

    @property
    def sort_key(self) -> tuple:
        """R, then Q, then P, then D; P items by type, then number."""
        return "RQPD".index(self.prefix), self.type_code, self.number

    @property
    def category(self) -> Category:
        """The item's category."""
        return CATEGORIES[self.prefix]

    @property
    def recurring(self) -> bool:
        """True for ongoing (P) items."""
        return self.prefix == "P"

    @property
    def defect(self) -> bool:
        """True for defects (D items)."""
        return self.prefix == "D"

    def closed_word(self, kind: str) -> str:
        """How a closing event reads: 'Completed', 'Cancelled'; a defect is 'Closed'."""
        return "Closed" if self.defect and kind == "completed" else kind.capitalize()

    @property
    def task_schedule(self) -> Schedule:
        """The schedule of an ongoing (P) item, which always has one."""
        if self.schedule is None:
            raise ValueError(f"{self.id} is not an ongoing (P) item, so it has no schedule")
        return self.schedule

    @property
    def last_cell(self) -> str:
        """The summary table's fourth cell: the origin date (R/Q), the
        short schedule (P: 'Fa/Sp', 'Every 90d') or the severity (D)."""
        if self.defect:
            return SEVERITIES[self.severity]
        return self.schedule.code if self.schedule else short(self.origin)

    # -- ordered views ----------------------------------------------------
    def sorted_log(self) -> list[LogEntry]:
        """Log entries by date; same-day entries keep their order."""
        return sorted(self.log, key=lambda e: e.date)

    def sorted_history(self) -> list[Event]:
        """History events by date; same-day events keep their order."""
        return sorted(self.history, key=lambda e: e.date)

    def numbered_events(self) -> list[Event]:
        """History events as `maint show` numbers them (corrections left out)."""
        return [e for e in self.sorted_history() if e.event != "corrected"]

    @property
    def former_ids(self) -> list[str]:
        """The IDs it had before being renumbered, oldest first."""
        return [e.data["from"] for e in self.sorted_history() if e.event == "renumbered" and "from" in e.data]

    def start_date(self) -> date | None:
        """Origin date, or failing that the earliest dated record."""
        dates = [self.origin] if self.origin else []
        dates += [e.date for e in self.log] + [e.date for e in self.numbered_events()]
        return min(dates) if dates else None

    def listed_from(self) -> date | None:
        """First day the item can be on a report: its origin date, or the day it
        was added to the tracker ("created" event) if that is later."""
        dates = [self.origin] + [e.date for e in self.history if e.event == "created"]
        return max((d for d in dates if d), default=None)

    # -- changes ----------------------------------------------------------
    def add_log(self, when: date, text: str, by: str | None = None) -> None:
        """Append a log entry."""
        if not text.strip():
            raise ValueError("The log entry is empty")
        self.log.append(LogEntry(when, text.strip(), by))

    def add_event(self, when: date, event: str, by: str | None = None, **data: Any) -> None:
        """Append a history event."""
        self.history.append(Event(when, event, {**data, "by": by} if by else data))

    def reschedule(self, schedule: Schedule, when: date) -> None:
        """Switch to a new schedule from `when` on, recording a "rescheduled" event."""
        if not self.recurring:
            raise ValueError(f"{self.id} is not an ongoing (P) item, so it has no schedule")
        old, new = self.task_schedule.to_dict(), schedule.to_dict()
        self._check_part_seasons(schedule)
        if old != new:
            change: dict[str, Any] = {"from": old, "to": new}
            self.add_event(when, "rescheduled", **change)
            self.schedule = schedule

    def rename(self, when: date, title: str) -> None:
        """Change the title, recording a "renamed" event."""
        if not title.strip():
            raise ValueError("The title is empty")
        if title.strip() != self.title:
            self.add_event(when, "renamed", **{"from": self.title})
            self.title = title.strip()

    def set_text(self, name: str, text: str, when: date) -> None:
        """Replace comments, next_steps, procedure or reference, recording an
        "updated" event if the text changed."""
        if name not in TEXT_FIELDS:
            raise ValueError(f"{name!r} is not one of {', '.join(TEXT_FIELDS)}")
        if text != getattr(self, name):
            setattr(self, name, text)
            self.add_event(when, "updated", field=name)

    def set_defect(self, severity: str, source: str, when: date) -> None:
        """Change a defect's severity and source, recording an "updated" event
        for each that changed."""
        if not self.defect:
            raise ValueError(f"{self.id} is not a defect (D item); only those have a severity")
        for name, value in (("severity", normalize_severity(severity)), ("source", source.strip())):
            if value != getattr(self, name):
                setattr(self, name, value)
                self.add_event(when, "updated", field=name)

    def set_consumables(self, text: str, when: date, schedule: Schedule | None = None) -> None:
        """Replace the consumables (see parse_consumables), recording an "updated"
        event if they changed. `schedule` is the one they have to fit when it's
        about to change too."""
        if not self.recurring and text.strip():
            raise ValueError(f"{self.id} is not an ongoing (P) item; only those replace consumables")
        new, old = parse_consumables(text), self.consumables
        self.consumables = new
        try:
            self._check_part_seasons(schedule or self.schedule)
        except ValueError:
            self.consumables = old
            raise
        if new != old:
            self.add_event(when, "updated", field="consumables")

    def _check_part_seasons(self, schedule: Schedule | None) -> None:
        """Parts with their own seasons need a seasonal schedule that has them all."""
        own = {s for c in self.consumables for s in c.get("seasons", [])}
        if not own:
            return
        seasons = schedule.seasons if isinstance(schedule, Seasonal) else None
        if seasons is None:
            raise ValueError("Only a seasonal task's consumables can have their own seasons "
                             "(remove the \"@ seasons\" first)")
        if missing := own - set(seasons):
            raise ValueError("A consumable's seasons must be among the task's; it isn't done in "
                             + ", ".join(S.NAMES[s] for s in S.ORDER if s in missing))

    @property
    def by_part(self) -> bool:
        """Are its consumables tracked one by one? Only if they aren't all
        replaced every round: some have their own seasons or are if needed."""
        return any(c.get("seasons") or c.get("if_needed") for c in self.consumables)

    def seasons_of(self, part: dict) -> list[str]:
        """The seasons a part is due in (a seasonal task's own, unless it has some)."""
        return part.get("seasons") or (self.schedule.seasons if isinstance(self.schedule, Seasonal) else [])

    def link(self, other_id: str, when: date, by: str | None = None) -> None:
        """Add a link to item `other_id` (only this side; see actions.link)."""
        if other_id == self.id:
            raise ValueError(f"{self.id} can't be linked to itself")
        if other_id in self.related:
            raise ValueError(f"{self.id} is already linked to {other_id}")
        self.related.append(other_id)
        self.add_event(when, "linked", by, item=other_id)

    def unlink(self, other_id: str, when: date, by: str | None = None) -> None:
        """Remove the link to item `other_id` (only this side)."""
        if other_id not in self.related:
            raise ValueError(f"{self.id} isn't linked to {other_id}")
        self.related.remove(other_id)
        self.add_event(when, "unlinked", by, item=other_id)

    @property
    def consumables_text(self) -> str:
        """The consumables as set_consumables reads them."""
        return "\n".join(c["name"] + (f": {c['part']}" if c.get("part") else "")
                         + (" @ " + ", ".join(S.NAMES[s] for s in c["seasons"]) if c.get("seasons") else "")
                         + (" @ if needed" if c.get("if_needed") else "")
                         for c in self.consumables)

    # -- corrections --------------------------------------------------------
    # Entries are numbered from 1 in date order, as `maint show` lists them.
    # Each correction leaves a "corrected" event describing what changed and
    # returns that description.
    def nth(self, entries: list, n: int, what: str):
        """Entry `n` (1-based) of `entries`, or a ValueError naming `what`."""
        if not 1 <= n <= len(entries):
            raise ValueError(f"{self.id} has no {what} number {n} (it has {len(entries)})")
        return entries[n - 1]

    def note_correction(self, today: date, what: str) -> str:
        """Record a "corrected" event; returns `what`."""
        self.add_event(today, "corrected", what=what)
        return what

    def _corrected(self, today: date, label: str, changes: list[str], hint: str) -> str:
        """Record `changes` to `label`, or complain that nothing was given."""
        if not changes:
            raise ValueError(f"Nothing to change: give {hint} or --delete")
        return self.note_correction(today, f"{label}: " + "; ".join(changes))

    @staticmethod
    def _redate(record: LogEntry | Event, when: date | None, changes: list[str]) -> None:
        """Move `record` to `when`, noting the change."""
        if when is not None and when != record.date:
            changes.append(f"date {_md(record.date)} -> {_md(when)}")
            record.date = when

    def correct_log(self, n: int, today: date, *, when: date | None = None,
                    text: str | None = None, delete: bool = False) -> str:
        """Change the date or text of log entry `n`, or delete it."""
        entry = self.nth(self.sorted_log(), n, "log entry")
        label = f"log entry {n} ({_md(entry.date)})"
        if delete:
            self.log.remove(entry)
            return self.note_correction(today, f"deleted {label}: '{entry.entry}'")
        changes: list[str] = []
        self._redate(entry, when, changes)
        if text is not None and text.strip() != entry.entry:
            changes.append(f"text was '{entry.entry}'")
            entry.entry = text.strip()
        return self._corrected(today, label, changes, "--date, --text")

    def correct_event(self, n: int, today: date, *, when: date | None = None,
                      result: str | None = None, until: str | None = None, delete: bool = False) -> str:
        """Change the date, result or until (a delay's end) of history event `n`, or delete it."""
        ev = self.nth(self.numbered_events(), n, "history event")
        label = f"history event {n} ({ev.event} {_md(ev.date)})"
        if delete:
            self.history.remove(ev)
            return self.note_correction(today, f"deleted {label}")
        changes: list[str] = []
        self._redate(ev, when, changes)
        for key, value in (("result", result), ("until", until)):
            if value is not None:
                changes.append(f"{key} {ev.data.get(key)!r} -> {value!r}")
                ev.data[key] = value
        if ev.event == "delayed" and ((ends := from_iso(ev.data.get("until"))) is None or ends <= ev.date):
            raise ValueError("A delay's 'until' date must come after the day it was made")
        return self._corrected(today, label, changes, "--date, --result, --until")

    def correct_origin(self, when: date | None, today: date) -> str:
        """Set (or clear) the origin date."""
        old, self.origin = self.origin, when
        return self.note_correction(today, f"origin {_md(old)} -> {_md(when)}")

    def correct_enclosure(self, n: int, today: date, *, title: str | None = None,
                          pages: str | None = None) -> str:
        """Change the title or the pages to print of enclosure `n`."""
        enc = self.nth(self.enclosures, n, "enclosure")
        changes: list[str] = []
        if title and title != enc.title:
            changes.append(f"title was '{enc.title}'")
            enc.title = title
        if pages is not None and (new := normalize_pages(pages)) != enc.pages:
            changes.append(f"pages to print {enc.pages or 'all'} -> {new or 'all'}")
            enc.pages = new
        return self._corrected(today, f"enclosure {n}", changes, "--title, --pages")

    # -- JSON -------------------------------------------------------------
    def to_dict(self) -> dict:
        """JSON form, as stored in items/<id>.json."""
        return {
            "id": self.id,
            "title": self.title,
            "origin": to_iso(self.origin),
            "schedule": self.schedule.to_dict() if self.schedule else None,
            **{name: getattr(self, name) for name in TEXT_FIELDS},
            "enclosures": [e.to_dict() for e in self.enclosures],
            **({"consumables": self.consumables} if self.consumables else {}),
            **({"related": self.related} if self.related else {}),
            **({"severity": self.severity, "source": self.source} if self.defect else {}),
            "log": [e.to_dict() for e in self.log],
            "history": [e.to_dict() for e in self.history],
        }

    @classmethod
    def from_dict(cls, d: dict) -> Item:
        """Inverse of to_dict; missing optional fields get their defaults."""
        return cls(
            id=d["id"],
            title=d["title"],
            origin=from_iso(d.get("origin")),
            schedule=Schedule.from_dict(d.get("schedule")),
            **{name: d.get(name, "") for name in TEXT_FIELDS},
            enclosures=[Enclosure.from_dict(e) for e in d.get("enclosures", [])],
            consumables=[{"name": c["name"], "part": c.get("part", ""),
                          **({"seasons": list(c["seasons"])} if c.get("seasons") else {}),
                          **({"if_needed": True} if c.get("if_needed") else {})}
                         for c in d.get("consumables", [])],
            related=list(d.get("related", [])),
            severity=d.get("severity", ""),
            source=d.get("source", ""),
            log=[LogEntry.from_dict(e) for e in d.get("log", [])],
            history=[Event.from_dict(e) for e in d.get("history", [])],
        )
