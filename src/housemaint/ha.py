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

percent_remaining runs from 100 just after a replacement to 0 on the due
date and stays at 0 while overdue (days_overdue says by how much). The due
date is the round's due date, or for a seasonal task the first day of its
season. Deferred tasks report "paused" with no due date; cancelled ones are
removed.
"""

from __future__ import annotations

import json
import re
from datetime import date

from . import __version__
from .engine import replay
from .model import Item
from .store import Store

PREFIX = "housemaint"
DISCOVERY = "homeassistant"
AVAILABILITY = f"{PREFIX}/status"
SUMMARY = f"{PREFIX}/consumables"


def key_of(item: Item) -> str:
    """A key that outlives renumbering: the item's first ID, lower-cased, with
    anything but letters and digits as underscores."""
    first = next((e.data["from"] for e in item.sorted_history() if e.event == "renumbered"), item.id)
    return re.sub(r"[^a-z0-9]+", "_", first.lower()).strip("_")


def status(item: Item, today: date, lead: int = 14) -> dict | None:
    """The state document for a task with consumables (None if cancelled)."""
    s = replay(item, today, lead)
    if s.closed:
        return None
    replaced = [p.closed for p in s.done if not p.skipped]
    last = replaced[-1] if replaced else None
    paused = bool(s.pause and s.pause.kind == "deferred")
    rnd = None if paused else s.round
    doc = {"key": key_of(item), "task_id": item.id, "title": item.title, "consumables": item.consumables,
           "schedule": item.schedule.describe(), "last_replaced": last and last.isoformat(),
           "next_due": None, "days_remaining": None, "days_overdue": 0, "percent_remaining": None,
           "due": False, "paused": paused}
    if rnd is not None:
        due = rnd.due or rnd.starts or rnd.opens  # dated, seasonal, as-needed (needed since it opened)
        start = last or item.start_date() or today
        span = max((due - start).days, 1)
        left = (due - today).days
        doc.update(next_due=due.isoformat(), days_remaining=max(left, 0),
                   days_overdue=0 if rnd.open_ended else max((today - rnd.deadline).days, 0),
                   percent_remaining=min(100, max(0, round(100 * left / span))), due=left <= 0)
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


def discovery(doc: dict) -> list[tuple[str, str]]:
    """(topic, payload) discovery messages creating a task's entities."""
    key = doc["key"]
    device = {"identifiers": [f"{PREFIX}_{key}"], "name": doc["title"], "manufacturer": "House Maintenance",
              "model": "Ongoing task with consumables", "sw_version": __version__}
    out = []
    for obj, name, platform, extra in _ENTITIES:
        config = {"name": name, "unique_id": f"{PREFIX}_{key}_{obj}",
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
