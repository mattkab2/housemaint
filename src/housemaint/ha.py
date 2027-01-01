"""What Home Assistant is told about consumables, as MQTT messages.

Every ongoing task that lists consumables (a furnace filter, a humidifier
water panel) is reported: a retained JSON state document per task, one of all
the tasks together for other apps (mfdHome), and four entities per task
through MQTT discovery (Remaining, Next due, Last replaced and Due) that read
the state document. A task whose consumables are tracked one by one
(Item.by_part) also reports each part, with the same entities on the task's
device; a part replaced only if needed has just Last replaced, since it's never
due. The topics, documents and entities are a contract with their readers,
described in addon/DOCS.md, "Consumables in Home Assistant".

percent_remaining runs from 100 just after a replacement down to 0 and stays
at 0 (days_overdue says how long the round has been overdue). On a dated
schedule it reaches 0 on the due date. A seasonal task or part counts down
its life instead, a year divided by its number of seasons, so it can reach 0
before its season comes round or still have some left when it does. The due
date (next_due, due) is the round's due date, or for a seasonal task the
first day of its season.
"""

from __future__ import annotations

import json
import re
from datetime import date
from typing import Any

from . import __version__
from .dates import to_iso
from .engine import part_due, replay
from .model import Item
from .schedule import Seasonal
from .store import Store

YEAR = 365.25
PREFIX = "housemaint"
DISCOVERY = "homeassistant"
AVAILABILITY = f"{PREFIX}/status"
SUMMARY = f"{PREFIX}/consumables"


def key_of(item: Item) -> str:
    """A key that outlives renumbering: the item's first ID, lower-cased, with
    anything but letters and digits as underscores."""
    return _slug((item.former_ids or [item.id])[0])


def _slug(text: str) -> str:
    """Letters and digits, lower-cased, the rest as underscores."""
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


# The timing fields of a task or part with nothing due.
_NO_TIMING: dict[str, Any] = {"next_due": None, "days_remaining": None, "days_overdue": 0,
                              "percent_remaining": None, "due": False}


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
    paused = bool(s.pause and s.pause.kind == "deferred")
    rnd = None if paused else s.round
    doc: dict[str, Any] = {"key": key_of(item), "task_id": item.id, "title": item.title,
                           "consumables": item.consumables, "schedule": item.task_schedule.describe(),
                           "last_replaced": to_iso(s.last_done), **_NO_TIMING, "paused": paused}
    start = item.start_date() or today
    seasons = len(item.schedule.seasons) if isinstance(item.schedule, Seasonal) else 0

    def round_timing(last: date | None) -> dict:
        """The timing of what's replaced in the open round, `last` replaced then."""
        if rnd is None:
            return {}
        due = rnd.due or rnd.starts or rnd.opens  # dated, seasonal, as-needed (needed since it opened)
        return _timing(due, None if rnd.open_ended else rnd.deadline, last, start, today, seasons)

    doc.update(round_timing(s.last_done))
    if item.by_part:
        parts: list[dict[str, Any]] = []
        for c in item.consumables:
            p = s.parts.get(c["name"])
            plast = p.last if p else None
            part = {"key": f"{doc['key']}_{_slug(c['name'])}", "task_key": doc["key"], "name": c["name"],
                    "part": c["part"], "seasons": item.seasons_of(c), "last_replaced": to_iso(plast),
                    **_NO_TIMING, "paused": paused}
            if c.get("if_needed"):
                part["if_needed"] = True
            elif not seasons:
                part.update(round_timing(plast))
            elif not paused and (occ := part_due(item, s, c)):
                part.update(_timing(occ.start, occ.end, plast, start, today, len(item.seasons_of(c))))
            parts.append(part)
        doc["parts"] = parts
        timed = [p for p in parts if p["percent_remaining"] is not None]
        if timed:
            doc.update(percent_remaining=min(p["percent_remaining"] for p in timed),
                       due=any(p["due"] for p in timed))
        if all(p.get("if_needed") for p in parts):  # its rounds replace nothing by themselves
            doc.update(_NO_TIMING, if_needed=True,
                       last_replaced=max((p["last_replaced"] for p in parts if p["last_replaced"]), default=None))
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
    """(topic, payload) discovery messages creating a task's (or a part's) entities.
    What's replaced only if needed gets just Last replaced; the others' messages
    are empty, which deletes any it had before."""
    key = doc["key"]
    device = {"identifiers": [f"{PREFIX}_{doc.get('task_key', key)}"], "name": doc["title"],
              "manufacturer": "House Maintenance", "model": "Ongoing task with consumables",
              "sw_version": __version__}
    prefix = f"{doc['name']} " if "task_key" in doc else ""
    out = []
    for obj, name, platform, extra in _ENTITIES:
        topic = f"{DISCOVERY}/{platform}/{PREFIX}_{key}/{obj}/config"
        if doc.get("if_needed") and obj != "last_replaced":
            out.append((topic, ""))
            continue
        config = {"name": prefix + (name if not prefix else name.lower()), "unique_id": f"{PREFIX}_{key}_{obj}",
                  "default_entity_id": f"{platform}.{PREFIX}_{key}_{obj}",  # e.g. sensor.housemaint_p002_remaining
                  "state_topic": state_topic(key), "availability_topic": AVAILABILITY,
                  "json_attributes_topic": state_topic(key) if obj == "remaining" else None,
                  "device": device, "origin": {"name": "House Maintenance", "sw_version": __version__},
                  **extra}
        out.append((topic, json.dumps({k: v for k, v in config.items() if v is not None})))
    return out


def removal(key: str) -> list[tuple[str, str]]:
    """Messages deleting a task's entities (an empty retained config)."""
    return [(f"{DISCOVERY}/{platform}/{PREFIX}_{key}/{obj}/config", "") for obj, _, platform, _ in _ENTITIES]


def summary(docs: list[dict], today: date) -> str:
    """The one-document summary other apps read."""
    return json.dumps({"updated": today.isoformat(), "tasks": docs})
