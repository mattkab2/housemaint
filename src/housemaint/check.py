"""`maint check`: validate the whole data folder and say exactly what's wrong.

Run it after editing files by hand, and before every unattended report
(`maint report` and `maint issue` run it first and stop if it finds errors).
It looks at config.json, items/, reports/ and enclosures; export/ is derived
(export.py) and left alone.
"""

from __future__ import annotations

import json
import shutil
import time
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from .dates import from_iso
from .migrate import DATA_VERSION, data_version
from .model import CYCLE_STATUSES, Item
from .render import (
    ENCLOSURE_MODES,
    PRINTABLE,
    LatexError,
    build_packet,
    compile_pdf,
    pdf_problem,
)
from .schedule import Schedule
from .store import LOCK_TIMEOUT, ReportRecord, Store


@dataclass
class Problem:
    """One thing `check` found."""
    level: str   # "error" or "warning"
    where: str
    message: str

    def __str__(self) -> str:
        """'ERROR   items/R002.json: not valid JSON ...'."""
        return f"{self.level.upper():7} {self.where}: {self.message}"


def _item_problems(store: Store, item: Item, soon: date) -> list[Problem]:
    """Problems inside one item that loaded cleanly."""
    out: list[Problem] = []
    where = f"items/{item.id}.json"
    err = lambda msg: out.append(Problem("error", where, msg))
    warn = lambda msg: out.append(Problem("warning", where, msg))

    dated = ([("origin date", item.origin)] + [("log entry dated", e.date) for e in item.log]
             + [(f"{e.event} event dated", e.date) for e in item.history])
    for what, d in dated:
        if d and d > soon:
            warn(f"{what} {d} is far in the future; typo?")
    for entry in item.log:
        if not entry.entry.strip():
            err(f"empty log entry on {entry.date}")
    for e in item.history:
        if item.defect and e.event in ("cancelled", "deferred", "delayed", "resumed"):
            err(f"{e.event} event on {e.date}: a defect is only closed (completed) or reopened")
        elif e.event == "status" and not item.recurring:
            err("status events only apply to ongoing (P) items")
        elif e.event == "status" and e.data.get("status") not in CYCLE_STATUSES:
            err(f"unknown status {e.data.get('status')!r} on {e.date}")
        elif e.event in ("skipped", "rescheduled", "replaced") and not item.recurring:
            err(f"{e.event} event on {e.date}: only ongoing (P) items have rounds and schedules")
        elif e.event == "rescheduled":
            try:
                Schedule.load(e.data["from"]), Schedule.load(e.data["to"])
            except (KeyError, TypeError, ValueError) as exc:
                err(f"schedule change on {e.date} can't be read: {exc}")
        elif e.event == "delayed":
            try:
                until = from_iso(e.data.get("until"))
            except ValueError:
                until = None
            if until is None:
                err(f"delay on {e.date} has no valid 'until' date")
            elif until <= e.date:
                err(f"delay on {e.date} ends on {until}, which isn't after it")
    for n, enc in enumerate(item.enclosures, 1):
        path, label = store.enclosures_dir / enc.file, f"enclosure {n} ({enc.file})"
        if not path.exists():
            err(f"{label} is missing from enclosures/")
        elif PRINTABLE.get(path.suffix.lower()) == "pdf":
            if problem := pdf_problem(path.name, path.read_bytes()):
                warn(f"{label} {problem} and won't print")
        elif PRINTABLE.get(path.suffix.lower()) == "markdown":
            try:
                path.read_bytes().decode("utf-8")
            except UnicodeDecodeError:
                warn(f"{label} is not UTF-8 text and may not print correctly")
    return out


def _link_problems(items: dict[str, Item]) -> list[Problem]:
    """Links must name an existing item, and that item must link back."""
    out = []
    for item in items.values():
        for other in item.related:
            where = f"items/{item.id}.json"
            if other == item.id:
                out.append(Problem("error", where, "linked to itself"))
            elif other not in items:
                out.append(Problem("error", where, f"linked to {other}, which doesn't exist"))
            elif item.id not in items[other].related:
                out.append(Problem("warning", where, f"linked to {other}, but {other} doesn't link back; "
                                   f"add \"{item.id}\" to its \"related\""))
    return out


def _stuck_lock(store: Store) -> bool | None:
    """None if the data folder isn't locked, or a change in progress lets go of
    it in time (at start-up the app itself makes some); else whether the lock
    was left behind (True) or is still held (False)."""
    deadline = time.monotonic() + LOCK_TIMEOUT
    while True:
        try:
            if store.stale_lock():
                return True
        except FileNotFoundError:
            return None
        if time.monotonic() > deadline:
            return False
        time.sleep(0.2)


def run_checks(store: Store, today: date | None = None, compile_test: bool = False) -> list[Problem]:
    """Check config, every item and report file, leftovers and tools, then
    dry-run the next report (and compile it if `compile_test`)."""
    today = today or date.today()
    problems: list[Problem] = []
    err = lambda where, msg: problems.append(Problem("error", where, msg))
    warn = lambda where, msg: problems.append(Problem("warning", where, msg))

    if not store.items_dir.exists():
        err(str(store.root), "no items/ folder here; is --data pointing at the right place?")
        return problems
    try:
        cfg = store.config()
        from_iso(cfg["report_anchor"])
        for rows in cfg["summary_rows"].values():
            int(rows)
        if int(cfg["report_interval_days"]) < 1:
            err("config.json", "report_interval_days must be at least 1")
        if cfg["sheets"] not in ("all", "changed", "none"):
            err("config.json", "sheets must be all, changed or none")
        if cfg["enclosures"] not in ENCLOSURE_MODES:
            err("config.json", "enclosures must be new, all or none")
    except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        err("config.json", f"invalid: {exc}")
        return problems
    found = data_version(store)
    if found > DATA_VERSION:
        err("config.json", f"data is in format {found}, newer than this version understands ({DATA_VERSION}); "
                           "restore the backup from before the update or reinstall the newer version")
        return problems
    if found < DATA_VERSION:
        warn("config.json", f"data is in format {found}; it will be upgraded to {DATA_VERSION} "
                            "the next time the web page or another command starts")

    loaded: dict[str, Item] = {}
    for path in sorted(store.items_dir.glob("*.json")):
        try:
            item = store.load_item_file(path)
        except ValueError as exc:
            where, _, msg = str(exc).partition(": ")
            err(where, msg or str(exc))
            continue
        loaded[item.id] = item
        problems += _item_problems(store, item, today + timedelta(days=60))
    problems += _link_problems(loaded)

    for path in sorted(store.reports_dir.glob("*.json")):
        where = f"reports/{path.name}"
        try:
            rec = ReportRecord.from_dict(json.loads(path.read_text(encoding="utf-8")))
        except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            err(where, f"invalid: {exc}")
            continue
        if rec.date.isoformat() != path.stem:
            err(where, f"contains the report for {rec.date}; file name must match")
        if rec.pdf and not (store.reports_dir / rec.pdf).exists():
            warn(where, f"issued PDF {rec.pdf} is missing")

    if (stale := _stuck_lock(store)) is not None:
        (warn if stale else err)(".lock", "lock file present; " + (
            "left by a program that has stopped; the next change clears it" if stale
            else f"another change has been running for over {LOCK_TIMEOUT} s"))
    if store.is_git_repo() and not shutil.which("git"):
        warn("git", "the data folder is versioned but git isn't installed here, "
                    "so changes made on this machine aren't being recorded")
    if not shutil.which("pdflatex"):
        warn("pdflatex", "not installed here, so PDFs can't be built on this machine")
    markdown = any(PRINTABLE.get(Path(e.file).suffix.lower()) == "markdown"
                   for item in loaded.values() for e in item.enclosures)
    if markdown and not shutil.which("lualatex"):
        warn("lualatex", "not installed here, so Markdown enclosures can't be printed on this machine")

    if not any(p.level == "error" for p in problems):
        d = store.next_report_date(today)
        try:
            packet = build_packet(store, d)
            if compile_test and shutil.which("pdflatex"):
                compile_pdf(packet.source, packet.attachments)
        except LatexError as exc:
            err(f"report {d}", str(exc))
        except Exception as exc:  # noqa: BLE001  anything else the engine trips over
            err(f"report {d}", f"{type(exc).__name__}: {exc}")
    return problems
