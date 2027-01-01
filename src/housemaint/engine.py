"""Decide what appears on a report and what its Evolution column says.

A report dated D covers the window (previous issued report, D]. If no
earlier report was issued, the window is the report interval before D.

Corrective (R) and proactive (Q) items
    * open items are listed from their origin date, or from the day they were
      added to the tracker if that was later (a "created" event);
    * an item completed or cancelled inside the window is listed once with
      "Completed" / "Cancelled", then drops off;
    * otherwise Evolution is the most significant change in the window:
      Created > Reopened > Resumed > Renamed > Updated (a log entry, edited
      text or new enclosure) > No Change.

Ongoing (P) items repeat in rounds (see schedule.py for when rounds open,
fall due and follow each other).
    * the item is listed while a round is open, plus once more as
      "Completed" or "Skipped" when the round is closed;
    * a round still open after its deadline stays listed, flagged overdue,
      until it is closed;
    * a schedule change takes effect on its date: rounds already closed keep
      their labels, and the open round is recalculated from the last
      completion under the new schedule;
    * Evolution is the round's status: Starts 09/21 (listed early, before its
      season), Due (or "Due 10/25" for dated rounds), Scheduling, In
      Progress, Reopened, Resumed, or Overdue if the deadline passed with no
      status set;
    * an as-needed task is listed only while a round is open: from when its
      status is set until it's done (or, if it was reopened, "Needed").

Defects (D items)
    * never on the biweekly report; the Defects report (defect_rows) lists
      them on request, open ones first, by severity.

Pausing (any item but a defect)
    * deferred: off the report indefinitely, until resumed. A deferred P item
      stops repeating. On resuming, its open round carries on if its deadline
      hasn't passed; otherwise the schedule restarts from the resume date, so
      a long pause doesn't come back as a backlog of overdue rounds.
    * delayed until a date: off the report until then, then back
      automatically. For a P item it's the current round that is held back.
    * either one shows once ("Deferred" / "Delayed 12/01") on the report
      covering the day it happened, so the paper record shows why the item
      left the table.

Consumables (parts)
    * each part's last replacement and next due season are replayed too:
      a completion replaces every part due in its round (or, if it lists
      parts, those it lists, on their own dates; a due part it marks skipped
      waits for its next season); a skipped round skips its due parts; a
      "replaced" event records a part changed between rounds;
    * a part falls due in the first of its seasons after the latest round
      that covered it (replaced or skipped) or season it was replaced in;
      a part never replaced is due from the task's start;
    * the parts due in a round are those due by then; for rounds after the
      open one, those whose seasons include the round's (seasonal tasks only:
      on other schedules every part is due every round);
    * a part replaced only if needed is never due, so only a completion that
      lists it or a "replaced" event replaces it.

History before 10/2026 comes from the LibreOffice summaries (05/29-10/04/2026).
Where a printed label can't be derived from the history ("Attempted",
"Quoted", or "Updated" with no log entry behind it), an "imported" event dated
to that summary holds it, and inside that report's window it wins, so every
old summary is reproduced exactly.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from itertools import islice

from .dates import from_iso
from .model import CATEGORIES, CYCLE_STATUSES, SEVERITIES, Category, Item
from .schedule import Round, Schedule, Seasonal
from .seasons import Occurrence, first_scheduled, next_occurrence, season_of
from .store import Store


@dataclass
class Part:
    """A consumable's replay state."""
    last: date | None = None          # last replaced
    covered: Occurrence | None = None  # latest season it was replaced or skipped in


@dataclass
class PastRound:
    """A closed round of a P item."""
    round: Round
    closed: date
    result: str = ""
    skipped: bool = False
    parts_before: dict[str, Part] = field(default_factory=dict)  # to undo on reopen

    @property
    def label(self) -> str:
        """The round's name, e.g. 'Fall 2026'."""
        return self.round.label


@dataclass
class Pause:
    """A deferral (no end date) or a delay (until a date)."""
    kind: str                  # "deferred" or "delayed"
    since: date
    until: date | None = None  # delays only

    @property
    def label(self) -> str:
        """What Evolution says on the report that shows the pause."""
        return f"Delayed {self.until:%m/%d}" if self.kind == "delayed" else "Deferred"


@dataclass
class State:
    """An item's state after replaying its history up to some date."""
    closed: tuple[str, date] | None = None  # (completed|cancelled, date); P items: cancelled only
    pause: Pause | None = None
    resumed: date | None = None             # last resume, explicit or a delay running out
    reopened: date | None = None            # last reopen that undid something
    round: Round | None = None              # P items: the open round
    done: list[PastRound] = field(default_factory=list)  # P items: closed rounds, oldest first
    status: str | None = None               # P items: the open round's status
    parts: dict[str, Part] = field(default_factory=dict)  # P items: consumables, by name

    @property
    def active_pause(self) -> Pause | None:
        """The deferral or delay in force, if any (None for closed items)."""
        return None if self.closed else self.pause

    @property
    def last_done(self) -> date | None:
        """P items: the last completion (skipped rounds don't count)."""
        return next((p.closed for p in reversed(self.done) if not p.skipped), None)

    def end_delay(self, on: date) -> None:
        """Lift a delay that has run out by `on`."""
        if self.pause and self.pause.until and self.pause.until <= on:
            self.resumed, self.pause = self.pause.until, None

    def hold_round(self, lead: int) -> None:
        """Hold the open round back until the delay in force, if any, ends."""
        if self.round and self.pause and self.pause.until:
            self.round = self.round.postponed(self.pause.until, lead)


def replay(item: Item, end: date, lead: int = 14) -> State:
    """Walk the item's history up to and including `end`. A P item starts on the
    schedule in force before its first "rescheduled" event, if it has one."""
    history = item.sorted_history()
    first_change = next((e for e in history if e.event == "rescheduled"), None)
    sched = Schedule.from_dict(first_change.data["from"]) if first_change else item.schedule
    s = State(round=sched.first_round(item.start_date() or end, lead) if sched else None)
    for e in history:
        if e.date > end:
            break
        s.end_delay(e.date)
        if sched and e.event in ("completed", "skipped"):
            rnd = s.round or (sched.on_demand(e.date) if e.event == "completed" else None)
            if rnd is not None:
                s.done.append(PastRound(rnd, e.date, e.data.get("result", ""), e.event == "skipped",
                                        {k: replace(v) for k, v in s.parts.items()}))
                _close_parts(item, s, rnd, e)
            s.round = sched.next_round(e.date, lead, rnd)
            s.status = s.pause = None
        elif e.event in ("completed", "cancelled"):
            s.closed, s.pause = (e.event, e.date), None  # closing ends any deferral or delay
        elif e.event == "reopened" and (s.closed or s.done):
            if s.closed:
                s.closed = None
            else:
                undone = s.done.pop()
                s.round, s.parts = undone.round, undone.parts_before
            s.reopened = e.date
        elif e.event == "replaced":
            for name in e.data.get("parts", []):
                _replace(s, name, e.date, None)
        elif e.event == "status":
            s.status = e.data.get("status")
            if s.round is None and sched:  # an as-needed task: work starting opens a round
                s.round = sched.on_demand(e.date)
        elif e.event == "deferred":
            s.pause = Pause("deferred", e.date)
        elif e.event == "delayed":
            s.pause = Pause("delayed", e.date, from_iso(e.data.get("until")))
            s.hold_round(lead)
        elif e.event == "rescheduled":
            sched = Schedule.load(e.data["to"])
            last = s.done[-1] if s.done else None
            s.round = (sched.next_round(last.closed, lead, last.round) if last
                       else sched.first_round(item.start_date() or e.date, lead))
            if s.round is None and s.status:  # now as needed, with work underway
                s.round = sched.on_demand(e.date)
            s.hold_round(lead)
        elif e.event == "resumed" and s.pause:
            if sched and s.pause.kind == "deferred":
                if s.round is None or s.round.deadline < e.date:  # restart rather than backlog
                    restart = sched.first_round(e.date, lead)
                    s.round = restart.with_grace(e.date, lead) if restart else None
                    s.status = None
            elif s.round is not None:  # a delay ended early
                s.round = replace(s.round, opens=e.date)
            s.resumed, s.pause = e.date, None
    s.end_delay(end)
    return s


def _replace(s: State, name: str, when: date, rnd: Round | None) -> None:
    """Part `name` replaced on `when` (in round `rnd`, if it closed one)."""
    p = s.parts.setdefault(name, Part())
    p.last = max(p.last or when, when)
    _cover(p, season_of(when))
    if rnd is not None and rnd.occ is not None:
        _cover(p, rnd.occ)


def _cover(p: Part, occ: Occurrence) -> None:
    """The part is done for season `occ` (never moves back)."""
    p.covered = max(p.covered or occ, occ)


def _close_parts(item: Item, s: State, rnd: Round, e) -> None:
    """Update the parts for round `rnd`, closed by completion or skip event `e`."""
    due = {c["name"] for c in due_parts(item, s, rnd)}
    given = e.data.get("parts") if e.event == "completed" else None
    for c in item.consumables:
        name = c["name"]
        if given is None:
            when = e.date if e.event == "completed" and name in due else None
        else:
            v = given.get(name)
            when = from_iso(v) if v and v != "skipped" else None
        if when is not None:
            _replace(s, name, when, rnd)
        elif name in due and rnd.occ is not None:
            _cover(s.parts.setdefault(name, Part()), rnd.occ)


def part_due(item: Item, s: State, part: dict) -> Occurrence | None:
    """The season a seasonal task's part is next due in (None if it's never due)."""
    if part.get("if_needed"):
        return None
    p = s.parts.get(part["name"])
    seasons = item.seasons_of(part)
    if p and p.covered:
        return first_scheduled(p.covered.next(), seasons)
    return first_scheduled(season_of(item.start_date() or date.today()), seasons)


def due_parts(item: Item, s: State, rnd: Round | None, open_round: bool = True) -> list[dict]:
    """The consumables due in round `rnd` (`open_round`: the one open in `s`;
    otherwise a later one, assuming the rounds before it are done on time)."""
    if rnd is None or rnd.occ is None or not isinstance(item.schedule, Seasonal):
        return [c for c in item.consumables if not c.get("if_needed")]
    out = []
    for c in item.consumables:
        occ = part_due(item, s, c)
        if occ is not None and occ <= rnd.occ and (open_round or rnd.occ.season in item.seasons_of(c)):
            out.append(c)
    return out


@dataclass
class Row:
    """One item's line on a report, plus what its sheet needs."""
    item: Item
    evolution: str
    overdue: bool = False
    round: Round | None = None              # P items: the round this row is about
    closed_on: date | None = None
    past_rounds: list[PastRound] = field(default_factory=list)
    log_since: date | None = None           # P items: earlier log entries belong to past rounds
    pause: Pause | None = None              # set on the one report that shows the pause
    parts: list[dict] | None = None         # consumables due in `round` (None: not worked out)

    @property
    def changed(self) -> bool:
        """Anything other than No Change."""
        return self.evolution != "No Change"

    def record(self) -> dict:
        """What the report archive keeps about this row: the cells as printed."""
        return {"id": self.item.id, "title": self.item.title, "evolution": self.evolution,
                "last": self.item.last_cell, "overdue": self.overdue}


def _in(d: date | None, start: date, end: date) -> bool:
    """Is `d` inside the window (start, end]?"""
    return d is not None and start < d <= end


def evaluate(item: Item, start: date, end: date, lead: int = 14) -> Row | None:
    """The item's row on a report covering (start, end], or None if it isn't listed."""
    listed = item.listed_from()
    if not item.category.biweekly or listed and listed > end:
        return None
    s = replay(item, end, lead)
    imported = next((e.data["evolution"] for e in reversed(item.sorted_history())
                     if e.event == "imported" and e.data.get("evolution") and _in(e.date, start, end)), None)

    def row(label: str, **kw) -> Row:
        """A row whose Evolution is `label`, unless an imported label overrides it."""
        return Row(item, imported or label, past_rounds=s.done, **kw)

    if s.closed:
        kind, when = s.closed
        return row(kind.capitalize(), closed_on=when) if _in(when, start, end) else None
    last = s.done[-1] if s.done else None
    if last and _in(last.closed, start, end):
        before = s.done[-2].closed if len(s.done) > 1 else None
        return row("Skipped" if last.skipped else "Completed", round=last.round,
                   closed_on=last.closed, log_since=before,
                   parts=due_parts(item, replace(s, parts=last.parts_before), last.round))
    since = last.closed if last else None
    if s.pause:
        return row(s.pause.label, round=s.round, log_since=since, pause=s.pause) \
            if _in(s.pause.since, start, end) else None

    if not item.recurring:
        changes = {e.event for e in item.history if _in(e.date, start, end)}
        return row("Created" if _in(listed, start, end)
                   else "Reopened" if _in(s.reopened, start, end)
                   else "Resumed" if _in(s.resumed, start, end)
                   else "Renamed" if "renamed" in changes
                   else "Updated" if "updated" in changes or any(_in(e.date, start, end) for e in item.log)
                   else "No Change")

    rnd = s.round
    if rnd is None or rnd.opens > end:
        return None
    overdue = end > rnd.deadline
    label = ((s.status and CYCLE_STATUSES.get(s.status))
             or ("Reopened" if _in(s.reopened, start, end) and not overdue else None)
             or ("Resumed" if _in(s.resumed, start, end) and not overdue else None)
             or ("Overdue" if overdue else rnd.short_status(end)))
    return row(label, overdue=overdue, round=rnd, log_since=since, parts=due_parts(item, s, rnd))


def projected(item: Item, s: State, lead: int = 14) -> Iterator[Round]:
    """The open round, then the rounds after it, assuming each is done on time
    (nothing for a closed or deferred item). Endless for a calendar schedule."""
    if not item.recurring or s.closed or (s.pause and s.pause.kind == "deferred"):
        return
    rnd = s.round
    while rnd is not None:
        yield rnd
        anchor = rnd.due or (rnd.occ.start if rnd.occ else rnd.opens)
        rnd = item.task_schedule.next_round(anchor, lead, rnd)


def upcoming(item: Item, on: date, lead: int = 14, count: int = 3) -> list[Round]:
    """The `count` rounds after the open one, assuming each is done on time."""
    return list(islice(projected(item, replay(item, on, lead), lead), 1, count + 1))


def season_checklist(store: Store, season: str, today: date) -> tuple[Occurrence, list[Row]]:
    """The seasonal checklist: the next `season` (the current one if we're in it)
    and a row for every round of a calendar-scheduled ongoing task that falls in
    it, by due date (seasonal rounds, due by the season's end, come last).
    Each row's Evolution says when it's due; a task due twice gets two rows."""
    occ = next_occurrence(season, today)
    lead, rows = store.lead, []
    for item in store.items():
        if not item.recurring or item.task_schedule.kind == "as_needed":
            continue
        s = replay(item, today, lead)
        last = s.done[-1].closed if s.done else None
        for n, rnd in enumerate(projected(item, s, lead)):
            if rnd.occ is not None and rnd.occ > occ or rnd.due and rnd.due > occ.end:
                break
            if rnd.occ == occ or (rnd.due and occ.start <= rnd.due):
                due = rnd.due or occ.end
                label = f"Due {due:%m/%d}" if rnd.due else f"By {due:%m/%d}"
                rows.append(Row(item, label, round=rnd, past_rounds=s.done, log_since=last,
                                parts=due_parts(item, s, rnd, open_round=n == 0)))
    rows.sort(key=lambda r: ((r.round and r.round.due) or occ.end, not (r.round and r.round.due), r.item.sort_key))
    return occ, rows


def defect_rows(store: Store, today: date, include_closed: bool = False) -> list[Row]:
    """The Defects report: a row per open defect (Evolution "Open"), by severity
    then ID; with `include_closed`, the closed ones follow ("Closed", with
    closed_on set)."""
    rows = []
    for item in store.items():
        listed = item.listed_from()
        if not item.defect or (listed and listed > today):
            continue
        s = replay(item, today, store.lead)
        if s.closed and not include_closed:
            continue
        rows.append(Row(item, item.closed_word(s.closed[0]) if s.closed else "Open",
                        closed_on=s.closed[1] if s.closed else None))
    rank = list(SEVERITIES)
    rows.sort(key=lambda r: (r.closed_on is not None, rank.index(r.item.severity), r.item.number))
    return rows


def closing_note(item: Item, on: date | None) -> str:
    """The note given when an item was closed on `on` (its completion's result)."""
    return next((e.data.get("result", "") for e in reversed(item.sorted_history())
                 if e.event == "completed" and e.date == on), "")


@dataclass
class Section:
    """One summary table: a category and its rows."""
    category: Category
    rows: list[Row] = field(default_factory=list)
    min_rows: int = 0


@dataclass
class Summary:
    """Everything one report shows."""
    date: dt.date
    window_start: dt.date  # exclusive
    sections: dict[str, Section]
    notes: str = ""
    paused: list[tuple[Item, Pause]] = field(default_factory=list)  # off the report

    def rows(self) -> list[Row]:
        """All rows, in R, Q, P order."""
        return [r for s in self.sections.values() for r in s.rows]


def window(store: Store, d: date) -> tuple[date, date]:
    """The (start, end] window a report dated `d` covers."""
    prev = store.previous_issued(d)
    if prev is None:
        prev = d - timedelta(days=store.lead)
    return prev, d


def build_summary(store: Store, d: date) -> Summary:
    """Evaluate every item for the report dated `d`."""
    cfg = store.config()
    lead = store.lead
    start, end = window(store, d)
    summary = Summary(d, start, {p: Section(cat, min_rows=int(cfg["summary_rows"].get(p, 0)))
                                 for p, cat in CATEGORIES.items() if cat.biweekly}, store.report(d).notes)
    for item in store.items():
        if row := evaluate(item, start, end, lead):
            summary.sections[item.prefix].rows.append(row)
        elif item.category.biweekly and (pause := replay(item, end, lead).active_pause):
            summary.paused.append((item, pause))
    return summary
