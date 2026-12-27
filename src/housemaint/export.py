"""export/status.json: every item's current status, for programs that read the
data folder (the home wiki reads it from the GitHub copy, see push.py).

An item's status isn't stored: engine.replay works it out from the history.
This file saves readers from reimplementing that. It's derived and never read
back, so it isn't part of the data format, and `maint check` ignores export/.
It holds nothing that changes by itself from day to day (days remaining,
percent left), so it only changes when the data does (or a delay runs out),
and it is rewritten only then.

The fields are described in addon/DOCS.md, "Reading the data".
"""

from __future__ import annotations

import json
from datetime import date

from .dates import to_iso
from .engine import part_due, replay
from .migrate import DATA_VERSION
from .model import Item
from .store import Store, _write_atomic

PATH = "export/status.json"
EXPORT_VERSION = 1  # raise when a field changes meaning or goes away (adding one is fine)


def item_status(item: Item, today: date, lead: int = 14) -> dict:
    """One item's entry in status.json."""
    s = replay(item, today, lead)
    status, since = s.closed or (s.pause and (s.pause.kind, s.pause.since)) or ("open", None)
    if item.defect and status == "completed":
        status = "closed"
    rnd = None if s.closed or status == "deferred" else s.round
    last_done = s.last_done if item.recurring else since if status in ("completed", "closed") else None
    return {
        "id": item.id,
        "former_ids": item.former_ids,
        "category": item.prefix, "type": item.type_code or None, "title": item.title,
        "origin": to_iso(item.origin), "status": status, "status_since": to_iso(since),
        "delayed_until": to_iso(s.pause.until) if status == "delayed" and s.pause else None,
        "schedule": item.schedule.describe() if item.schedule else None,
        "round": rnd.label if rnd else None,
        "round_status": s.status if rnd else None,
        "next_due": to_iso(rnd.deadline) if rnd and not rnd.open_ended else None,
        "last_done": to_iso(last_done), "related": item.related, "consumables": item.consumables,
        **({"parts": [_part(item, s, c, status == "deferred") for c in item.consumables]}
           if item.part_seasons else {}),
        **({"severity": item.severity, "source": item.source} if item.defect else {}),
    }


def _part(item: Item, s, c: dict, deferred: bool) -> dict:
    """One consumable's entry under "parts"."""
    p = s.parts.get(c["name"])
    occ = None if deferred or s.closed else part_due(item, s, c)
    return {"name": c["name"], "part": c["part"], "seasons": item.seasons_of(c),
            "last_replaced": to_iso(p and p.last), "next_due": to_iso(occ.end if occ else None)}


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
