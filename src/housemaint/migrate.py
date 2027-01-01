"""Keep the data folder in step with the code across updates.

config.json records the data format as "data_version" (a folder without it is
format 1, the format the LibreOffice import was written in). When an update
changes how anything is stored, it raises DATA_VERSION and adds a migration
from the previous format to MIGRATIONS. On start-up (`maint` or the web page):

    * data in the current format: nothing happens;
    * older data: the folder is copied to .snapshots/ first, then each
      migration runs in turn under the folder's lock. The version is written
      after each step, so an interrupted upgrade resumes at the step that
      failed (each step must be safe to run again on a half-done folder).
      While it's unfinished, config.json names the snapshot ("upgrading"),
      so a retry doesn't replace the untouched copy with a half-done one;
    * newer data (an update was rolled back): nothing is touched and the
      program refuses to start, because older code would silently drop
      whatever the newer format added. Restore the backup taken before the
      update, or reinstall the newer version.

Rules for a migration: take the data folder's path, rewrite files with
store._write_atomic, never delete anything the user wrote, return lines for
the log, and come with a test that upgrades the frozen folder in
tests/fixtures/.

Formats:
    1  as imported from LibreOffice (ongoing tasks numbered P001, P002, ...)
    2  ongoing tasks numbered within a type: P-HVAC01, P-PLMB01, ...
Formats from 3 on only added something optional, so there is nothing to
convert; each has a number so an older version won't run and silently drop it:
    3  ongoing tasks may list consumables
    4  items may be linked to each other ("related")
    5  consumables may have their own seasons; completions may list the parts
       replaced, and "replaced" events record parts changed between rounds
    6  defects: D items, with "severity" and "source"
    7  enclosures may say which "pages" to print
"""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path

from .model import make_id
from .store import Store, _dump, _write_atomic, renumber_files

DATA_VERSION = 8

# Words in a title that suggest an ongoing task's type, tried in this order.
_TYPE_WORDS = [
    ("APPL", ("dryer", "washer", "fridge", "refrigerator", "oven", "range hood", "microwave", "appliance")),
    ("HVAC", ("hvac", "furnace", "filter", "humidifier", "air condition", "heat pump", "duct", "thermostat")),
    ("PLMB", ("plumb", "water", "sprinkler", "drain", "pipe", "sump", "toilet", "faucet", "hose", "septic")),
    ("SAFE", ("smoke", "carbon monoxide", "detector", "extinguisher", "radon", "alarm")),
    ("ELEC", ("electric", "breaker", "panel", "gfci", "outlet", "wiring", "generator", "surge")),
    ("EXTR", ("roof", "gutter", "flashing", "siding", "mortar", "deck", "window", "chimney", "kickout",
              "sealant", "exterior", "brick")),
    ("YARD", ("lawn", "yard", "tree", "mulch", "grading", "garden", "leaves", "shrub")),
    ("INTR", ("paint", "door", "floor", "carpet", "interior", "drywall", "caulk")),
]
FALLBACK_TYPE = "INTR"


def guess_type(title: str) -> str | None:
    """The type a task's title suggests ('Refrigerator Coil Cleaning' -> 'APPL'), or None."""
    t = title.lower()
    return next((code for code, words in _TYPE_WORDS if any(w in t for w in words)), None)


def _typed_ongoing_ids(root: Path) -> list[str]:
    """Format 1 -> 2: P001-style IDs become P-<type><nn>, the type guessed from
    the title; items keep their order within a type. Safe to repeat: an item
    already moved (its new file records the old ID) isn't moved again."""
    items, notes = root / "items", []
    read = lambda p: json.loads(p.read_text(encoding="utf-8"))
    moved = {e["from"]: p.stem for p in items.glob("P-*.json")
             for e in read(p).get("history", []) if e.get("event") == "renumbered"}
    old_files = sorted((p for p in items.glob("P*.json") if re.fullmatch(r"P\d{3,}", p.stem)),
                       key=lambda p: int(p.stem[1:]))
    for path in old_files:
        old = path.stem
        new = moved.get(old)
        if new is None:
            d = read(path)
            code = guess_type(d.get("title", "")) or FALLBACK_TYPE
            used = [int(p.stem[6:]) for p in items.glob(f"P-{code}*.json") if p.stem[6:].isdigit()]
            new = make_id("P", max(used, default=0) + 1, code)
            d["id"] = new
            for enc in d.get("enclosures", []):
                enc["file"] = enc["file"].replace(f"{old}/", f"{new}/", 1)
            d.setdefault("history", []).append({"date": date.today().isoformat(), "event": "renumbered",
                                                "from": old, "note": "IDs now include the task's type"})
            _write_atomic(items / f"{new}.json", _dump(d))
            notes.append(f"{old} is now {new} ({d.get('title', '')})"
                         + ("" if guess_type(d.get("title", "")) else
                            f"; type not clear from the title, so {code}: change it if that's wrong"))
        renumber_files(root, old, new)
        path.unlink()
    return notes


# MIGRATIONS[n] upgrades a format-n folder to format n + 1 and returns lines for the log.
MIGRATIONS: dict[int, Callable[[Path], list[str] | None]] = {
    1: _typed_ongoing_ids,
    2: lambda root: [],  # consumables are a new, optional field
    3: lambda root: [],  # so are links
    4: lambda root: [],  # and part seasons, completion parts, "replaced" events
    5: lambda root: [],  # and defects
    6: lambda root: [],  # and an enclosure's pages to print
    7: lambda root: [],  # and consumables replaced only if needed
}

SNAPSHOTS_KEPT = 3


class NewerDataError(RuntimeError):
    """The data folder was written by a newer version of the program."""


def data_version(store: Store) -> int:
    """The format the folder is in (1 if config.json doesn't say)."""
    return int(store.raw_config().get("data_version", 1))


def snapshot(store: Store, label: str) -> Path:
    """Copy config, items, reports and enclosures to .snapshots/<time>-<label>/,
    keeping only the newest few snapshots."""
    root = store.root / ".snapshots"
    dest = root / f"{datetime.now():%Y%m%d-%H%M%S}-{label}"
    n = 1
    while dest.exists():
        dest, n = dest.with_name(f"{dest.name.rsplit('~', 1)[0]}~{n}"), n + 1
    dest.mkdir(parents=True)
    for name in ("config.json", "items", "reports", "enclosures"):
        src = store.root / name
        if src.is_dir():
            shutil.copytree(src, dest / name)
        elif src.exists():
            shutil.copy2(src, dest / name)
    for old in sorted(p for p in root.iterdir() if p.is_dir())[:-SNAPSHOTS_KEPT]:
        shutil.rmtree(old)
    return dest


def migrate(store: Store) -> list[str]:
    """Bring the folder up to DATA_VERSION; returns what was done (empty if nothing)."""
    if not store.items_dir.exists():
        return []  # not a data folder (yet); `maint init` writes the current version
    found = data_version(store)
    if found > DATA_VERSION:
        raise NewerDataError(
            f"The data folder is in format {found}, written by a newer version of housemaint; "
            f"this version only understands format {DATA_VERSION}. Nothing was changed. "
            "Restore the backup taken before the update, or install the newer version again.")
    if found == DATA_VERSION:
        return []
    done = []
    with store.change(f"upgrade data from format {found} to {DATA_VERSION}"):
        found = data_version(store)  # another process may have upgraded it meanwhile
        if found < DATA_VERSION and not store.raw_config().get("upgrading"):
            where = snapshot(store, f"before-format-{DATA_VERSION}").relative_to(store.root)
            store.set_config("upgrading", str(where))
            done.append(f"Copied the data to {where} before upgrading")
        for n in range(found, DATA_VERSION):
            done += MIGRATIONS[n](store.root) or []
            store.set_config("data_version", n + 1)
            done.append(f"Upgraded the data from format {n} to {n + 1}")
        store.set_config("upgrading", None)
    return done
