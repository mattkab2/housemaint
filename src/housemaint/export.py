"""export/status.json: every item's current status, for programs that read the
data folder (the home wiki reads it from the GitHub copy, see push.py).

An item's status isn't stored: engine.replay works it out from the history.
This file saves readers from reimplementing that. It's derived and never read
back, so it isn't part of the data format, and `maint check` ignores export/.
It holds nothing that changes by itself from day to day (days remaining,
percent left), so it only changes when the data does (or a delay runs out),
and it is rewritten only then.

    {"export_version": 1, "data_version": 4,
     "items": [{"id": "P-HVAC02", "former_ids": ["P002"], "category": "P",
                "type": "HVAC", "title": "Replace Furnace Filter", "origin": "2026-03-01",
                "status": "open", "status_since": null, "delayed_until": null,
                "schedule": "Every 30 days", "round": "Due 11/04/2026",
                "round_status": "scheduling", "next_due": "2026-11-04",
                "last_done": "2026-10-05", "related": ["R004"],
                "consumables": [{"name": "Furnace filter", "part": "16x25x1 MERV 8"}]}]}

status is open, completed, cancelled, deferred or delayed (status_since is the
day that happened). For ongoing (P) tasks, round is the open round, round_status
"scheduling" or "in_progress" once set, and next_due the day it's due by (a
seasonal round: the season's last day); next_due is null for an as-needed task
and while deferred. last_done is the last completion (P tasks: of a round, not
counting skipped ones).

A defect (category "D") is "open" or "closed" and also has "severity"
(hazard, major or minor) and "source" (free text, possibly empty).

A seasonal task whose consumables have their own seasons also lists "parts":
[{"name", "part", "seasons", "last_replaced", "next_due"}], next_due being the
last day of the season the part is next due in (null while deferred).
"""

from __future__ import annotations

import json
from datetime import date

from .engine import part_due, replay
from .migrate import DATA_VERSION
from .model import Item
from .store import Store, _write_atomic

PATH = "export/status.json"
EXPORT_VERSION = 1  # raise when a field changes meaning or goes away (adding one is fine)


def _iso(d: date | None) -> str | None:
    """A date as YYYY-MM-DD, or None."""
    return d.isoformat() if d else None


def item_status(item: Item, today: date, lead: int = 14) -> dict:
    """One item's entry in status.json."""
    s = replay(item, today, lead)
    status, since = s.closed or (s.pause and (s.pause.kind, s.pause.since)) or ("open", None)
    if item.defect and status == "completed":
        status = "closed"
    rnd = None if s.closed or status == "deferred" else s.round
    if item.recurring:
        done = [p.closed for p in s.done if not p.skipped]
        last_done = done[-1] if done else None
    else:
        last_done = since if status in ("completed", "closed") else None
    return {
        "id": item.id,
        "former_ids": [e.data["from"] for e in item.sorted_history()
                       if e.event == "renumbered" and "from" in e.data],
        "category": item.prefix, "type": item.type_code or None, "title": item.title,
        "origin": _iso(item.origin), "status": status, "status_since": _iso(since),
        "delayed_until": _iso(s.pause.until) if status == "delayed" and s.pause else None,
        "schedule": item.schedule.describe() if item.schedule else None,
        "round": rnd.label if rnd else None,
        "round_status": s.status if rnd else None,
        "next_due": _iso(rnd.deadline) if rnd and not rnd.open_ended else None,
        "last_done": _iso(last_done), "related": item.related, "consumables": item.consumables,
        **({"parts": [_part(item, s, c, status == "deferred") for c in item.consumables]}
           if item.part_seasons else {}),
        **({"severity": item.severity, "source": item.source} if item.defect else {}),
    }


def _part(item: Item, s, c: dict, deferred: bool) -> dict:
    """One consumable's entry under "parts"."""
    p = s.parts.get(c["name"])
    occ = None if deferred or s.closed else part_due(item, s, c)
    return {"name": c["name"], "part": c["part"], "seasons": item.seasons_of(c),
            "last_replaced": _iso(p and p.last), "next_due": _iso(occ.end if occ else None)}


def status_json(store: Store, today: date) -> str:
    """The whole file's text."""
    doc = {"export_version": EXPORT_VERSION, "data_version": DATA_VERSION,
           "items": [item_status(i, today, store.lead) for i in store.items()]}
    return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"


def refresh(store: Store, today: date) -> bool:
    """Rewrite export/status.json and commit it, if it changed; True if it did."""
    with store.change("Status export updated"):
        path, text = store.root / PATH, status_json(store, today)
        if path.exists() and path.read_text(encoding="utf-8") == text:
            return False
        _write_atomic(path, text)
        return True
