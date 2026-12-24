"""Folder-based storage.

    data/
      config.json              report cadence, page settings and data format (migrate.py)
      items/R015.json          one file per item
      reports/2026-10-04.json  one record per report: notes box, issue time, rows printed
      reports/2026-10-04.pdf   the issued report
      enclosures/Q003/...      files attached to items (permits, receipts, photos)
      enclosures/_removed/     enclosures taken off an item, kept just in case
      export/status.json       each item's status, derived for other programs (export.py)
      .snapshots/              copies taken before a data upgrade (see migrate.py)

Every write goes to a temporary file first and is then renamed into place,
so a power cut never leaves a half-written file (worth having on an SD
card). Changes are made under a lock file (.lock) so the command line and
the web page can't interleave edits. If the data folder is a git
repository, every change is committed, giving a full history and an easy
way to keep a copy off the Pi (`maint backup` pushes it).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from .dates import to_iso
from .model import ID_RE, ONGOING_TYPES, Enclosure, Item, make_id

DEFAULT_CONFIG: dict[str, Any] = {
    # Reports fall every `report_interval_days` days counting from this date.
    "report_anchor": "2026-10-04",
    "report_interval_days": 14,
    # Minimum rows per summary table (empty rows are left for handwriting).
    "summary_rows": {"R": 15, "Q": 11, "P": 13},
    # Which items get a sheet in the printed packet: "changed" (any Evolution
    # but No Change), "all" or "none". The add-on sets it from its options.
    "sheets": "changed",
    # Past rounds listed on a recurring item's sheet.
    "sheet_past_rounds": 6,
    # Which enclosures print behind their item's sheet: "new" (added during the
    # period), "all" or "none". The add-on sets it from its options.
    "enclosures": "new",
    # Types of ongoing (P) task: code -> name. The code is part of the ID (P-HVAC01).
    "ongoing_types": ONGOING_TYPES,
    # Commit every change when the data folder is a git repository.
    "git_commit": True,
    # Link printed as a QR code on each sheet; "{id}" becomes the item's ID.
    # Empty for no QR code. The add-on sets it from its "qr_link" option.
    "qr_link": "",
}

LOCK_TIMEOUT = 15      # seconds to wait for another writer
LOCK_STALE = 300       # a lock older than this is assumed abandoned
_LOCK_RE = re.compile(r"^(\S+) pid (\d+) start (\S+) ")


def _start_time(pid: int) -> str | None:
    """When process `pid` started (Linux /proc clock ticks), or None if it isn't running."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    return stat.rsplit(")", 1)[1].split()[19]


def _lock_abandoned(text: str) -> bool:
    """Was this lock taken on this machine by a process that has since ended?
    (After a crash or an add-on restart the lock is cleared at once instead of
    after LOCK_STALE.) False when that can't be told, e.g. a lock taken over
    Samba from another computer."""
    m = _LOCK_RE.match(text)
    if not m or m[1] != socket.gethostname() or not Path("/proc/self/stat").exists():
        return False
    return _start_time(int(m[2])) != m[3]


class LockError(RuntimeError):
    """Another change is holding the data folder's lock."""


def _write_atomic(path: Path, data: str | bytes) -> None:
    """Write via a temporary file and rename, so readers never see half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data.encode("utf-8") if isinstance(data, str) else data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _read_json(path: Path) -> Any:
    """Parse a UTF-8 JSON file."""
    return json.loads(path.read_text(encoding="utf-8"))


def _dump(data: Any) -> str:
    """JSON as stored on disk: indented, non-ASCII kept readable."""
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def renumber_files(root: Path, old: str, new: str) -> None:
    """Move an item's enclosure folder when its ID changes (safe to repeat)."""
    src, dest = root / "enclosures" / old, root / "enclosures" / new
    if src.exists() and not dest.exists():
        shutil.move(str(src), str(dest))


def _free_name(folder: Path, name: str) -> Path:
    """folder/name, or folder/name-2, name-3, ... if that is taken."""
    path, stem, suffix, n = folder / name, Path(name).stem, Path(name).suffix, 2
    while path.exists():
        path, n = folder / f"{stem}-{n}{suffix}", n + 1
    return path


@dataclass
class ReportRecord:
    """What is stored about one report."""
    date: date
    notes: str = ""
    issued: str | None = None          # ISO timestamp once issued
    pdf: str | None = None             # file name in reports/
    rows: list[dict] = field(default_factory=list)  # printed rows (Row.record()), for the archive

    def to_dict(self) -> dict:
        """JSON form."""
        return {"date": to_iso(self.date), "notes": self.notes, "issued": self.issued,
                "pdf": self.pdf, "rows": self.rows}

    @classmethod
    def from_dict(cls, d: dict) -> ReportRecord:
        """Inverse of to_dict."""
        return cls(date.fromisoformat(d["date"]), d.get("notes", ""), d.get("issued"), d.get("pdf"), d.get("rows", []))


class Store:
    """The data folder."""

    def __init__(self, root: str | os.PathLike) -> None:
        """Use the data folder at `root` (it needn't exist yet)."""
        self.root = Path(root)
        self.items_dir = self.root / "items"
        self.reports_dir = self.root / "reports"
        self.enclosures_dir = self.root / "enclosures"

    # -- config -----------------------------------------------------------
    def raw_config(self) -> dict[str, Any]:
        """config.json exactly as stored ({} if there is none)."""
        path = self.root / "config.json"
        return _read_json(path) if path.exists() else {}

    def set_config(self, key: str, value: Any) -> None:
        """Change one setting in config.json (None removes it), leaving the rest as written."""
        cfg = self.raw_config()
        if value is None:
            cfg.pop(key, None)
        else:
            cfg[key] = value
        _write_atomic(self.root / "config.json", _dump(cfg))

    def config(self) -> dict[str, Any]:
        """DEFAULT_CONFIG overlaid with config.json (nested dicts are merged), so a
        setting added by an update takes its default until it's changed."""
        cfg, raw = json.loads(json.dumps(DEFAULT_CONFIG)), self.raw_config()
        for key, value in raw.items():
            if isinstance(value, dict) and isinstance(cfg.get(key), dict):
                cfg[key].update(value)
            else:
                cfg[key] = value
        if cfg.pop("print_new_enclosures", True) is False and "enclosures" not in raw:
            cfg["enclosures"] = "none"  # the setting it replaced (before 1.1.0)
        return cfg

    @property
    def lead(self) -> int:
        """The report period in days (also how far ahead a dated round is listed)."""
        return int(self.config()["report_interval_days"])

    def init(self, git: bool = False) -> None:
        """Create the folder layout and config.json, and optionally a git repository."""
        for d in (self.items_dir, self.reports_dir, self.enclosures_dir):
            d.mkdir(parents=True, exist_ok=True)
        if not (self.root / "config.json").exists():
            from .migrate import (
                DATA_VERSION,  # a new folder starts in the current format
            )
            _write_atomic(self.root / "config.json", _dump({**DEFAULT_CONFIG, "data_version": DATA_VERSION}))
        if git and not self.is_git_repo():
            self._git("init", "-q")
            if not (self.root / ".gitignore").exists():
                (self.root / ".gitignore").write_text(".lock\n*.tmp\n.snapshots/\n", encoding="utf-8")
            self.commit("Start maintenance records")

    # -- locking and versioning -------------------------------------------
    @contextmanager
    def lock(self) -> Iterator[None]:
        """Hold .lock for the duration of a change, waiting up to LOCK_TIMEOUT
        for another writer. A lock older than LOCK_STALE, or left by a process
        on this machine that no longer exists, is broken."""
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.root / ".lock"
        deadline = time.monotonic() + LOCK_TIMEOUT
        while True:
            try:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                break
            except FileExistsError:
                try:
                    if self.stale_lock():
                        path.unlink()
                        continue
                except FileNotFoundError:
                    continue
                if time.monotonic() > deadline:
                    holder = path.read_text(errors="replace").strip() if path.exists() else "?"
                    raise LockError(f"The data folder is busy (locked by {holder}). "
                                    f"If nothing else is running, delete {path}.") from None
                time.sleep(0.2)
        with os.fdopen(fd, "w") as fh:
            fh.write(f"{socket.gethostname()} pid {os.getpid()} start {_start_time(os.getpid()) or '-'} "
                     f"at {datetime.now():%Y-%m-%d %H:%M:%S}\n")
        try:
            yield
        finally:
            path.unlink(missing_ok=True)

    def stale_lock(self) -> bool:
        """Is .lock older than LOCK_STALE, or left by a process on this machine
        that has ended? (FileNotFoundError if there is no lock.)"""
        path = self.root / ".lock"
        return (time.time() - path.stat().st_mtime > LOCK_STALE
                or _lock_abandoned(path.read_text(errors="replace")))

    @contextmanager
    def change(self, message: str) -> Iterator[None]:
        """Hold the lock for a change, then commit it with `message` if it succeeded."""
        with self.lock():
            yield
            self.commit(message)

    def is_git_repo(self) -> bool:
        """Is the data folder versioned?"""
        return (self.root / ".git").exists()

    def _git(self, *args: str, check: bool = True, env: dict | None = None,
             timeout: float = 120) -> subprocess.CompletedProcess:
        """Run git in the data folder (with `env` added to the environment)."""
        if not shutil.which("git"):
            raise RuntimeError("git is not installed")
        return subprocess.run(["git", "-C", str(self.root), *args], capture_output=True, text=True,
                              check=check, timeout=timeout, env={**os.environ, **env} if env else None)

    def commit(self, message: str) -> bool:
        """Commit all changes in the data folder. Returns False when versioning is off."""
        if not (self.config().get("git_commit", True) and self.is_git_repo() and shutil.which("git")):
            return False
        self._git("add", "-A")
        if self._git("diff", "--cached", "--quiet", check=False).returncode != 0:
            self._git("-c", "user.name=housemaint", "-c", "user.email=housemaint@localhost",
                      "commit", "-q", "-m", message)
        return True

    def backup(self) -> str:
        """Push the history to the repository's first remote; returns 'remote/branch'."""
        if not self.is_git_repo():
            raise RuntimeError("The data folder is not a git repository (run `maint init --git`).")
        remotes = self._git("remote").stdout.split()
        if not remotes:
            raise RuntimeError("No git remote configured. Add one with "
                               f"`git -C {self.root} remote add origin <url>`.")
        branch = self._git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        proc = self._git("push", "-q", remotes[0], branch, check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"git push failed: {proc.stderr.strip()}")
        return f"{remotes[0]}/{branch}"

    # -- items ------------------------------------------------------------
    def items(self) -> list[Item]:
        """Every item: R, Q, then P (by type), each by number."""
        items = [self.load_item_file(path) for path in self.items_dir.glob("*.json")]
        return sorted(items, key=lambda i: i.sort_key)

    def load_item_file(self, path: Path) -> Item:
        """Load one item file; errors name the file so a bad hand edit is easy to find."""
        try:
            item = Item.from_dict(_read_json(path))
        except json.JSONDecodeError as exc:
            raise ValueError(f"items/{path.name}: not valid JSON (line {exc.lineno}: {exc.msg})") from None
        except (KeyError, TypeError, ValueError) as exc:
            detail = f"missing field {exc}" if isinstance(exc, KeyError) else str(exc)
            raise ValueError(f"items/{path.name}: {detail}") from None
        if path.stem != item.id:
            raise ValueError(f"items/{path.name} contains item {item.id}; file name and ID must match")
        return item

    def get(self, item_id: str) -> Item:
        """One item by ID (case-insensitive), or by an ID it had before being
        renumbered; KeyError if there is none."""
        key = item_id.strip().upper()
        path = self.items_dir / f"{key}.json"
        if path.exists():
            return self.load_item_file(path)
        if current := self.former_ids().get(key):
            return self.load_item_file(self.items_dir / f"{current}.json")
        raise KeyError(f"No item {key}")

    def former_ids(self) -> dict[str, str]:
        """Old ID -> current ID, for every item that has been renumbered."""
        return {e.data["from"]: item.id for item in self.items() for e in item.history
                if e.event == "renumbered" and "from" in e.data}

    def save(self, item: Item) -> None:
        """Write the item's file."""
        _write_atomic(self.items_dir / f"{item.id}.json", _dump(item.to_dict()))

    def next_id(self, prefix: str, type_code: str = "") -> str:
        """One more than the highest number used so far in the category (P items:
        in the type). Former IDs count, so an old link never finds a new item."""
        if prefix == "P" and type_code not in self.config()["ongoing_types"]:
            raise ValueError(f"Unknown type {type_code!r} for an ongoing task: use one of "
                             + ", ".join(self.config()["ongoing_types"]))
        start = make_id(prefix, 0, type_code)[:-2 if prefix == "P" else -3]
        ids = [p.stem for p in self.items_dir.glob(f"{start}*.json")] + list(self.former_ids())
        used = [int(m[2] or m[4]) for i in ids if i.startswith(start) and (m := ID_RE.match(i))]
        return make_id(prefix, max(used, default=0) + 1, type_code)

    def renumber(self, item: Item, new_id: str, when: date) -> None:
        """Give `item` a new ID: its file and enclosure folder move, enclosure paths
        and the links in other items follow, and a "renumbered" event keeps the
        old ID findable."""
        old = item.id
        renumber_files(self.root, old, new_id)
        item.id = new_id
        for enc in item.enclosures:
            enc.file = enc.file.replace(f"{old}/", f"{new_id}/", 1)
        item.add_event(when, "renumbered", **{"from": old})
        self.save(item)
        (self.items_dir / f"{old}.json").unlink(missing_ok=True)
        for other in self.items():
            if old in other.related:
                other.related[other.related.index(old)] = new_id
                self.save(other)

    def related(self, item: Item) -> list[Item]:
        """The items `item` is linked to, in report order (missing ones left out;
        `maint check` reports them)."""
        found = []
        for other_id in item.related:
            try:
                found.append(self.get(other_id))
            except (KeyError, ValueError):
                pass
        return sorted(found, key=lambda i: i.sort_key)

    # -- enclosures -------------------------------------------------------
    def add_enclosure(self, item: Item, name: str, data: bytes, title: str, when: date,
                      pages: str = "") -> Enclosure:
        """Save `data` as enclosures/<id>/<name> (renamed if taken) and attach it to the item."""
        safe = Path(name).name.strip().replace("/", "_") or "file"
        dest = _free_name(self.enclosures_dir / item.id, safe)
        _write_atomic(dest, data)
        enc = Enclosure(title=title, file=f"{item.id}/{dest.name}", added=when, pages=pages)
        item.enclosures.append(enc)
        return enc

    def remove_enclosure(self, item: Item, n: int, today: date) -> str:
        """Detach enclosure `n` (1-based), moving its file to enclosures/_removed/."""
        enc = item.nth(item.enclosures, n, "enclosure")
        item.enclosures.remove(enc)
        src = self.enclosures_dir / enc.file
        if src.exists():
            dest_dir = self.enclosures_dir / "_removed"
            dest_dir.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), _free_name(dest_dir, f"{item.id}-{src.name}"))
        return item.note_correction(
            today, f"removed enclosure {n} ('{enc.title}', {enc.file}); file kept in enclosures/_removed/")

    # -- reports ----------------------------------------------------------
    def reports(self) -> list[ReportRecord]:
        """Every report record, oldest first."""
        return sorted((ReportRecord.from_dict(_read_json(p)) for p in self.reports_dir.glob("*.json")),
                      key=lambda r: r.date)

    def report(self, d: date) -> ReportRecord:
        """The record for the report dated `d` (a blank one if there is none yet)."""
        path = self.reports_dir / f"{d.isoformat()}.json"
        return ReportRecord.from_dict(_read_json(path)) if path.exists() else ReportRecord(d)

    def save_report(self, rec: ReportRecord, pdf: bytes | None = None) -> None:
        """Write a report record, and its PDF if given (setting rec.pdf)."""
        if pdf is not None:
            rec.pdf = f"{rec.date.isoformat()}.pdf"
            _write_atomic(self.reports_dir / rec.pdf, pdf)
        _write_atomic(self.reports_dir / f"{rec.date.isoformat()}.json", _dump(rec.to_dict()))

    def previous_issued(self, before: date) -> date | None:
        """Date of the latest report issued before `before`."""
        return max((r.date for r in self.reports() if r.issued and r.date < before), default=None)

    def missed_reports(self, today: date, limit: int = 6) -> list[date]:
        """Report dates on the cadence that have passed since the latest issued
        report without one being issued, newest first (at most `limit`)."""
        last = max((r.date for r in self.reports() if r.issued), default=date.min)
        anchor = date.fromisoformat(self.config()["report_anchor"])
        d, out = self.next_report_date(today) - timedelta(days=self.lead), list[date]()
        while d > last and d >= anchor and len(out) < limit:
            out.append(d)
            d -= timedelta(days=self.lead)
        return out

    def next_report_date(self, today: date) -> date:
        """The first date on the report cadence that is today or later."""
        anchor, step = date.fromisoformat(self.config()["report_anchor"]), self.lead
        k = -(-(today - anchor).days // step)  # ceiling division, works for negative deltas too
        return anchor + timedelta(days=k * step)
