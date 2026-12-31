"""Operations that change data, shared by the command line and the web page.

Each one holds the data folder's lock, re-reads what it changes, saves, and
commits (when the folder is versioned). `by` names the person making the
change; it is stamped on every log entry and history event the change adds.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path
from typing import Any

from .engine import build_summary, due_parts, replay
from .model import (
    TEXT_FIELDS,
    Enclosure,
    Item,
    category_prefix,
    normalize_pages,
    normalize_severity,
    normalize_status,
    parse_consumables,
)
from .render import check_pages, pdf_problem, render_pdf
from .schedule import Schedule
from .store import ReportRecord, Store

# Events recorded by `record_event`, keyed by the verb the user sees.
EVENT_VERBS = {"complete": "completed", "close": "completed", "cancel": "cancelled", "reopen": "reopened",
               "skip": "skipped", "defer": "deferred", "delay": "delayed", "resume": "resumed"}
# A defect is only closed and reopened ("complete" closes one too).
DEFECT_VERBS = {"close", "complete", "reopen"}


def edit(store: Store, item_id: str, message: str, mutate: Callable[[Item], Any],
         by: str | None = None) -> tuple[Item, Any]:
    """Load an item under the lock, apply `mutate`, stamp `by` on what it added,
    save and commit. Returns the item and whatever `mutate` returned."""
    item_id = item_id.strip().upper()
    with store.change(f"{item_id}: {message}" + (f" ({by})" if by else "")):
        item = store.get(item_id)
        logs, events = len(item.log), len(item.history)
        result = mutate(item)
        if by:
            for entry in item.log[logs:]:
                entry.by = entry.by or by
            for event in item.history[events:]:
                event.data.setdefault("by", by)
        store.save(item)
    return item, result


def _clean(text: str) -> str:
    """Text from a form or file, as stored."""
    return text.replace("\r\n", "\n").strip("\n")


def create_item(store: Store, category: str, title: str, origin: date,
                schedule: Schedule | None = None, last_done: date | None = None,
                first_log: str = "", by: str | None = None, today: date | None = None,
                type_code: str = "", severity: str = "", source: str = "",
                procedure: str = "", reference: str = "", consumables: str = "") -> Item:
    """Create an item with the next free ID in its category (for an ongoing task,
    in its type). An origin earlier than `today` is recorded with a "created"
    event, so the item still shows as Created on the next report. `first_log`
    is logged on the origin date; any item but an ongoing task gets "Item
    created" without one, so its sheet's log doesn't start empty. A defect
    needs a `severity` and may have a `source`."""
    prefix = category_prefix(category)
    if prefix != "P" and (schedule or last_done or type_code or consumables.strip()):
        raise ValueError("Only ongoing (P) items have a type, a schedule, a last-done date or consumables")
    if prefix != "D" and (severity or source.strip()):
        raise ValueError("Only defects (D items) have a severity and source")
    if prefix == "D":
        severity = normalize_severity(severity)
    if prefix == "P" and not type_code:
        raise ValueError("Choose the ongoing task's type (" + ", ".join(store.config()["ongoing_types"]) + ")")
    today = today or date.today()
    with store.lock():
        item = Item(store.next_id(prefix, type_code.strip().upper()), title.strip(), origin, schedule,
                    procedure=_clean(procedure), reference=_clean(reference),
                    consumables=parse_consumables(consumables), severity=severity, source=source.strip())
        if origin and origin < today:
            item.add_event(today, "created", by)
        if last_done:
            item.add_event(last_done, "completed", by, result="Recorded when the task was added")
        if first_log.strip() or prefix != "P":
            item.add_log(origin, first_log.strip() or "Item created", by)
        store.save(item)
        store.commit(f"{item.id}: created '{item.title}'" + (f" ({by})" if by else ""))
    return item


def add_log(store: Store, item_id: str, text: str, when: date, by: str | None = None) -> Item:
    """Add a log entry."""
    return edit(store, item_id, f"log {when:%m/%d/%y}", lambda it: it.add_log(when, text), by)[0]


def set_status(store: Store, item_id: str, status: str, when: date, by: str | None = None) -> Item:
    """Set the status of a P item's current round."""
    status = normalize_status(status)

    def mutate(item: Item) -> None:
        """Record the status."""
        if not item.recurring:
            raise ValueError(f"{item.id} is not an ongoing (P) item; only P rounds have a status")
        item.add_event(when, "status", status=status)

    return edit(store, item_id, f"status {status}", mutate, by)[0]


def record_event(store: Store, item_id: str, verb: str, when: date, log: str = "",
                 until: date | None = None, by: str | None = None,
                 parts: dict[str, date | None] | None = None) -> Item:
    """complete, close, cancel, reopen, skip, defer, delay (needs `until`) or resume,
    plus a log entry if `log` is given (for a P round or a defect it's also the
    result). Defects are only closed (close or complete) and reopened.
    Completing a round may say which consumables were replaced, `parts` mapping
    each name to the day it was replaced or None for skipped; every part due in
    the round must then be listed."""
    event = EVENT_VERBS[verb]
    data: dict[str, Any] = {}
    if event == "delayed":
        if until is None or until <= when:
            raise ValueError("The delay date must be after the day it's made")
        data["until"] = until.isoformat()

    def mutate(item: Item) -> None:
        """Check the event makes sense for this item, then record it."""
        lead = store.lead
        if item.defect and verb not in DEFECT_VERBS:
            raise ValueError(f"{item.id} is a defect, which can only be closed or reopened")
        if verb == "close" and not item.defect:
            raise ValueError(f"{item.id} is not a defect: complete or cancel it instead")
        if event == "skipped" and not item.recurring:
            raise ValueError(f"{item.id} is not an ongoing (P) item; only P rounds can be skipped")
        if event == "skipped" and replay(item, when, lead).round is None:
            raise ValueError(f"{item.id} has no open round to skip")
        if event == "resumed" and replay(item, when, lead).active_pause is None:
            raise ValueError(f"{item.id} isn't deferred or delayed")
        if event == "reopened" and not ((s := replay(item, when, lead)).closed or s.done):
            raise ValueError(f"{item.id} has nothing to reopen (it isn't completed, cancelled or skipped)")
        if parts is not None:
            if event != "completed":
                raise ValueError("Only completing a round records which parts were replaced")
            data["parts"] = _check_parts(item, parts, when, lead)
        if log.strip():
            item.add_log(when, log)
            if (item.recurring or item.defect) and event in ("completed", "skipped"):
                data["result"] = log.strip()
        item.add_event(when, event, **data)

    return edit(store, item_id, f"{event} {when:%m/%d/%y}", mutate, by)[0]


def _check_parts(item: Item, parts: dict[str, date | None], when: date, lead: int) -> dict[str, str]:
    """The "parts" of a completion, checked: known names, no dates after it, and
    every part due in the open round replaced or skipped."""
    s = replay(item, when, lead)
    if not item.recurring or s.round is None:
        raise ValueError(f"{item.id} has no open round, so no parts to record")
    names = {c["name"] for c in item.consumables}
    if unknown := set(parts) - names:
        raise ValueError(f"{item.id} has no consumable named " + ", ".join(sorted(unknown)))
    if late := [n for n, d in parts.items() if d and d > when]:
        raise ValueError("A part can't be replaced after the round is completed: " + ", ".join(late))
    if missing := [c["name"] for c in due_parts(item, s, s.round) if c["name"] not in parts]:
        raise ValueError("Record each part due this round as replaced or skipped: " + ", ".join(missing))
    return {n: d.isoformat() if d else "skipped" for n, d in parts.items()}


def record_replacement(store: Store, item_id: str, names: list[str], when: date, log: str = "",
                       by: str | None = None) -> Item:
    """Record consumables replaced between rounds (it doesn't close a round)."""

    def mutate(item: Item) -> None:
        """Check the names, then record them."""
        known = [c["name"] for c in item.consumables]
        if not item.recurring or not known:
            raise ValueError(f"{item.id} has no consumables")
        if not names or (unknown := set(names) - set(known)):
            raise ValueError("Choose which consumables were replaced" if not names
                             else f"{item.id} has no consumable named " + ", ".join(sorted(unknown)))
        if log.strip():
            item.add_log(when, log)
        item.add_event(when, "replaced", parts=[n for n in known if n in names])

    return edit(store, item_id, f"replaced {', '.join(names)} {when:%m/%d/%y}", mutate, by)[0]


def reschedule(store: Store, item_id: str, schedule: Schedule, when: date,
               keep_notice: bool = False, by: str | None = None) -> Item:
    """Change a P item's schedule from `when` on (optionally keeping its notice)."""

    def mutate(item: Item) -> None:
        """Swap in the new schedule."""
        if keep_notice and item.schedule and schedule.kind != "as_needed":  # as needed has no notice
            schedule.with_notice(item.schedule.notice)
        item.reschedule(schedule, when)

    return edit(store, item_id, f"schedule {schedule.code}", mutate, by)[0]


def set_notice(store: Store, item_id: str, days: int, when: date, by: str | None = None) -> Item:
    """Change how early a P item is listed."""

    def mutate(item: Item) -> None:
        """Reschedule with the same rules and the new notice."""
        if not item.recurring:
            raise ValueError(f"{item.id} is not an ongoing (P) item, so it has no notice")
        item.reschedule(Schedule.load(item.task_schedule.to_dict()).with_notice(days), when)

    return edit(store, item_id, f"notice {days}d", mutate, by)[0]


def edit_item(store: Store, item_id: str, changes: dict[str, Any], when: date,
              effective: date | None = None, by: str | None = None) -> tuple[Item, str]:
    """Change what an item is, as one commit. `changes` may hold title, origin (a
    date or None), severity, source, schedule (a Schedule, in force from
    `effective`, by default `when`), consumables (as text), type_code and the
    TEXT_FIELDS; only those that differ are recorded. Returns the item and the
    ID it had, which a new type changes (the old one keeps finding it)."""

    def mutate(item: Item) -> str:
        """Apply the changes; returns the old ID."""
        old, schedule = item.id, changes.get("schedule")
        if "title" in changes:
            item.rename(when, changes["title"])
        if "origin" in changes and changes["origin"] != item.origin:
            item.correct_origin(changes["origin"], when)
        if "severity" in changes or "source" in changes:
            item.set_defect(changes.get("severity", item.severity), changes.get("source", item.source), when)
        if "consumables" in changes:
            item.set_consumables(changes["consumables"], when, schedule)
        if schedule:
            item.reschedule(schedule, effective or when)
        for name in TEXT_FIELDS:
            if name in changes:
                item.set_text(name, _clean(changes[name]), when)
        if "type_code" in changes:  # last: it moves files, so nothing may fail after it
            if not item.recurring:
                raise ValueError(f"{item.id} is not an ongoing (P) item, so it has no type")
            code = changes["type_code"].strip().upper()
            if code != item.type_code:
                store.renumber(item, store.next_id("P", code), when)
        return old

    names = ", ".join("type" if name == "type_code" else name.replace("_", " ") for name in changes)
    return edit(store, item_id, f"edited {names}", mutate, by)


def link(store: Store, item_id: str, other_id: str, when: date, by: str | None = None,
         remove: bool = False) -> tuple[Item, Item]:
    """Link two items as related (or, with `remove`, unlink them). The link is
    recorded on both, so each lists the other. Returns both items."""
    verb = "unlinked from" if remove else "linked to"
    with store.lock():
        a, b = store.get(item_id), store.get(other_id)
        if a.id == b.id:
            raise ValueError(f"{a.id} can't be linked to itself")
        for x, y in ((a, b), (b, a)):
            (x.unlink if remove else x.link)(y.id, when, by)
        store.save(a)
        store.save(b)
        store.commit(f"{a.id} {verb} {b.id}" + (f" ({by})" if by else ""))
    return a, b


def enclose(store: Store, item_id: str, name: str, data: bytes, title: str, when: date,
            by: str | None = None, pages: str = "") -> tuple[Item, Enclosure]:
    """Attach a file to an item, printing `pages` of it (see normalize_pages).
    A PDF that can't be printed is refused."""
    if problem := pdf_problem(name, data):
        raise ValueError(f"{name} {problem}, so it can't be printed. "
                         "Save it again as a new PDF without protection and attach that one")
    pages = normalize_pages(pages)
    check_pages(name, data, pages)

    def mutate(item: Item) -> Enclosure:
        """Store the file and record the update."""
        enc = store.add_enclosure(item, name, data, title.strip() or Path(name).stem, when, pages)
        item.add_event(when, "updated", field="enclosures")
        return enc

    return edit(store, item_id, f"enclosed {name}", mutate, by)


def correct(store: Store, item_id: str, what: str, n: int | None = None, *,
            when: date | None = None, text: str | None = None, result: str | None = None,
            until: date | None = None, title: str | None = None, pages: str | None = None,
            delete: bool = False, today: date | None = None, by: str | None = None) -> tuple[Item, str]:
    """Fix or delete a log entry, history event or enclosure, or change the origin.
    Returns the item and a description of the correction."""
    today = today or date.today()
    if what != "origin" and n is None:
        raise ValueError(f"Which {what}? Use the numbers shown for the item")
    if what == "origin" and when is None and not delete:
        raise ValueError("Give the new origin date (or delete it)")

    def mutate(item: Item) -> str:
        """Apply the correction; returns its description."""
        if what == "origin":
            return item.correct_origin(None if delete else when, today)
        assert n is not None  # checked above for everything but the origin
        if what == "log":
            return item.correct_log(n, today, when=when, text=text, delete=delete)
        if what == "event":
            return item.correct_event(n, today, when=when, delete=delete, result=result,
                                      until=until.isoformat() if until else None)
        if what == "enclosure":
            if delete:
                return store.remove_enclosure(item, n, today)
            enc = item.nth(item.enclosures, n, "enclosure")
            path = store.enclosures_dir / enc.file
            if pages is not None and (new := normalize_pages(pages)) != enc.pages and path.exists():
                check_pages(path.name, path.read_bytes(), new)
            return item.correct_enclosure(n, today, title=title, pages=pages)
        raise ValueError(f"Can't correct {what!r}: use log, event, enclosure or origin")

    return edit(store, item_id, "correction", mutate, by)


def add_note(store: Store, d: date, text: str) -> ReportRecord:
    """Add a line to a report's notes box ("- " is added unless it's already a bullet)."""
    line = text if text.lstrip().startswith(("-", "*")) else f"- {text}"
    return _edit_notes(store, d, "note added", lambda old: old.rstrip("\n") + "\n" + line if old else line)


def set_notes(store: Store, d: date, notes: str) -> ReportRecord:
    """Replace a report's whole notes box."""
    return _edit_notes(store, d, "notes edited", lambda old: _clean(notes))


def _edit_notes(store: Store, d: date, message: str, change: Callable[[str], str]) -> ReportRecord:
    """Rewrite report `d`'s notes with `change`, refusing a report that has been issued."""
    with store.change(f"report {d}: {message}"):
        rec = store.report(d)
        if rec.issued:
            raise ValueError(f"The {d:%m/%d/%Y} report has already been issued")
        rec.notes = change(rec.notes)
        store.save_report(rec)
    return rec


def issue(store: Store, d: date, sheets: str | None = None, enclosures: str | None = None,
          force: bool = False) -> tuple[ReportRecord, list[str]]:
    """Render the report dated `d`, store its PDF and mark it issued.
    Returns the record and any warnings from building the PDF."""
    if (issued := store.report(d).issued) and not force:
        raise ValueError(f"The {d:%m/%d/%Y} report was already issued at {issued}")
    with store.change(f"report {d}: issued"):
        summary = build_summary(store, d)
        pdf, warnings = render_pdf(store, d, sheets, enclosures, summary)
        rec = store.report(d)
        rec.issued = datetime.now().isoformat(timespec="seconds")
        rec.rows = [r.record() for r in summary.rows()]
        store.save_report(rec, pdf)
    return rec, warnings
