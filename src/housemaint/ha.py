"""What Home Assistant is told about consumables, as MQTT messages.

Every ongoing task that lists consumables (a furnace filter, a humidifier
water panel) is reported. Its state is one JSON document:

    housemaint/consumable/<key>/state   (retained)
    {"key": "p_hvac02", "task_id": "P-HVAC02", "title": "Replace Furnace Filter",
     "consumables": [{"name": "Furnace filter", "part": "16x25x1 MERV 8"}],
     "schedule": "Every 30 days", "last_replaced": "2026-10-05",
     "next_due": "2026-11-04", "days_remaining": 14, "days_overdue": 0,
     "percent_remaining": 47, "due": false, "paused": false}

and all of them together, for other apps (mfdHome), on

    housemaint/consumables              (retained; {"updated": ..., "tasks": [...]})

`key` is the task's first ID, lower-cased, so the Home Assistant entities
survive a change of type (P002 -> P-HVAC01 keeps key "p002").

Home Assistant gets four entities per task through MQTT discovery, grouped
under a device named after the task: Remaining (%), Next due (date), Last
replaced (date) and Due (on/off). They read the state document above.

percent_remaining runs from 100 just after a replacement down to 0 and stays
at 0 (days_overdue says how long the round has been overdue). On a dated
schedule it reaches 0 on the due date. A seasonal task or part counts down
its life instead, a year divided by its number of seasons (spring and fall:
six months), so it can reach 0 before its season comes round or still have
some left when it does. The due date (next_due, due) is the round's due
date, or for a seasonal task the first day of its season. Deferred tasks report "paused" with no due date; cancelled ones are
removed.

A seasonal task whose consumables have their own seasons (see model.py) also
reports each part, in the task's document under "parts" and on its own topic
housemaint/consumable/<key>_<part>/state, with the same four entities per part
on the task's device (e.g. sensor.housemaint_p_hvac02_main_filter_remaining):

    {"key": "p_hvac02_main_filter", "task_key": "p_hvac02", "name": "Main filter",
     "part": "20x25x4", "seasons": ["spring", "fall"], "last_replaced": ...,
     "next_due": ..., "days_remaining": ..., "days_overdue": ...,
     "percent_remaining": ..., "due": ..., "paused": ...}

The task's own percent_remaining is then its lowest part's, and it is due
while any part is.
"""

from __future__ import annotations

import json
import re
from datetime import date
from typing import Any

from . import __version__
from .engine import part_due, replay
from .model import Item
from .schedule import Seasonal

YEAR = 365.25
from .store import Store

PREFIX = "housemaint"
DISCOVERY = "homeassistant"
AVAILABILITY = f"{PREFIX}/status"
SUMMARY = f"{PREFIX}/consumables"


def key_of(item: Item) -> str:
    """A key that outlives renumbering: the item's first ID, lower-cased, with
    anything but letters and digits as underscores."""
    first = next((e.data["from"] for e in item.sorted_history() if e.event == "renumbered"), item.id)
    return _slug(first)


def _slug(text: str) -> str:
    """Letters and digits, lower-cased, the rest as underscores."""
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def _timing(due: date, deadline: date | None, last: date | None, start: date, today: date,
            seasons: int = 0) -> dict:
    """next_due, days_remaining, days_overdue, percent_remaining and due for a due
    date; with `seasons`, the percentage is of a life of a year / seasons."""
    since = last or start
    left = (due - today).days
    if seasons:
        percent = 100 * (1 - (today - since).days / (YEAR / seasons))
    else:
        percent = 100 * left / max((due - since).days, 1)
    return {"next_due": due.isoformat(), "days_remaining": max(left, 0),
            "days_overdue": 0 if deadline is None else max((today - deadline).days, 0),
            "percent_remaining": min(100, max(0, round(percent))), "due": left <= 0}


def status(item: Item, today: date, lead: int = 14) -> dict | None:
    """The state document for a task with consumables (None if cancelled)."""
    s = replay(item, today, lead)
    if s.closed:
        return None
    replaced = [p.closed for p in s.done if not p.skipped]
    last = replaced[-1] if replaced else None
    paused = bool(s.pause and s.pause.kind == "deferred")
    rnd = None if paused else s.round
    doc: dict[str, Any] = {"key": key_of(item), "task_id": item.id, "title": item.title, "consumables": item.consumables,
           "schedule": item.task_schedule.describe(), "last_replaced": last and last.isoformat(),
           "next_due": None, "days_remaining": None, "days_overdue": 0, "percent_remaining": None,
           "due": False, "paused": paused}
    start = item.start_date() or today
    if rnd is not None:
        due = rnd.due or rnd.starts or rnd.opens  # dated, seasonal, as-needed (needed since it opened)
        seasons = len(item.schedule.seasons) if isinstance(item.schedule, Seasonal) else 0
        doc.update(_timing(due, None if rnd.open_ended else rnd.deadline, last, start, today, seasons))
    if item.part_seasons:
        parts: list[dict[str, Any]] = []
        for c in item.consumables:
            p = s.parts.get(c["name"])
            plast = p.last if p else None
            part: dict[str, Any] = {"key": f"{doc['key']}_{_slug(c['name'])}", "task_key": doc["key"], "name": c["name"],
                    "part": c["part"], "seasons": item.seasons_of(c), "last_replaced": plast and plast.isoformat(),
                    "next_due": None, "days_remaining": None, "days_overdue": 0, "percent_remaining": None,
                    "due": False, "paused": paused}
            occ = None if paused else part_due(item, s, c)
            if occ is not None:
                part.update(_timing(occ.start, occ.end, plast, start, today, len(item.seasons_of(c))))
            parts.append(part)
        doc["parts"] = parts
        timed = [p for p in parts if p["percent_remaining"] is not None]
        if timed:
            doc.update(percent_remaining=min(p["percent_remaining"] for p in timed),
                       due=any(p["due"] for p in timed))
    return doc


def states(store: Store, today: date) -> list[dict]:
    """State documents for every task with consumables, by ID."""
    docs = (status(i, today, store.lead) for i in store.items() if i.recurring and i.consumables)
    return [d for d in docs if d]


# Entities per task: (object id, name, platform, extra discovery fields).
_ENTITIES = [
    ("remaining", "Remaining", "sensor", {"unit_of_measurement": "%", "state_class": "measurement",
                                         "icon": "mdi:air-filter",
                                         "value_template": "{{ value_json.percent_remaining }}"}),
    ("next_due", "Next due", "sensor", {"device_class": "date",
                                        "value_template": "{{ value_json.next_due }}"}),
    ("last_replaced", "Last replaced", "sensor", {"device_class": "date",
                                                  "value_template": "{{ value_json.last_replaced }}"}),
    ("due", "Due", "binary_sensor", {"device_class": "problem",
                                    "value_template": "{{ 'ON' if value_json.due else 'OFF' }}"}),
]


def state_topic(key: str) -> str:
    """Where a task's state document is published."""
    return f"{PREFIX}/consumable/{key}/state"


def entity_docs(doc: dict) -> list[dict]:
    """A task's state document, then its parts' (each has its own entities)."""
    return [doc] + [{**p, "title": doc["title"]} for p in doc.get("parts", [])]


def discovery(doc: dict) -> list[tuple[str, str]]:
    """(topic, payload) discovery messages creating a task's (or a part's) entities."""
    key = doc["key"]
    device = {"identifiers": [f"{PREFIX}_{doc.get('task_key', key)}"], "name": doc["title"],
              "manufacturer": "House Maintenance", "model": "Ongoing task with consumables",
              "sw_version": __version__}
    prefix = f"{doc['name']} " if "task_key" in doc else ""
    out = []
    for obj, name, platform, extra in _ENTITIES:
        config = {"name": prefix + (name if not prefix else name.lower()), "unique_id": f"{PREFIX}_{key}_{obj}",
                  "default_entity_id": f"{platform}.{PREFIX}_{key}_{obj}",  # e.g. sensor.housemaint_p002_remaining
                  "state_topic": state_topic(key), "availability_topic": AVAILABILITY,
                  "json_attributes_topic": state_topic(key) if obj == "remaining" else None,
                  "device": device, "origin": {"name": "House Maintenance", "sw_version": __version__},
                  **extra}
        out.append((f"{DISCOVERY}/{platform}/{PREFIX}_{key}/{obj}/config",
                    json.dumps({k: v for k, v in config.items() if v is not None})))
    return out


def removal(key: str) -> list[tuple[str, str]]:
    """Messages deleting a task's entities (an empty retained config)."""
    return [(f"{DISCOVERY}/{platform}/{PREFIX}_{key}/{obj}/config", "") for obj, _, platform, _ in _ENTITIES]


def summary(docs: list[dict], today: date) -> str:
    """The one-document summary other apps read."""
    return json.dumps({"updated": today.isoformat(), "tasks": docs})
