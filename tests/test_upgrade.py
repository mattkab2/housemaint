"""Updating the program must leave the data, and what it prints, as they were.

tests/fixtures/data-v1 is a frozen data folder in data format 1, as the
LibreOffice import wrote it: a made-up house whose history has the shape of
a real one (26 items, eight summaries from the old system, renames, deferrals,
a reopened item, one enclosure). data-v2, data-v3 and data-v4 are the same
folder as each later format stored it (data-v4 also links R006 and Q003).
These tests check that the current code reads every one of them cleanly,
reproduces the old summaries, and prints exactly the reports recorded in
tests/golden/. When a change to the printout is intended, regenerate the
golden files and review the diff:

    PYTHONPATH=src python tests/test_upgrade.py --update-golden

When the data format changes, raise migrate.DATA_VERSION, add the migration,
and keep these fixtures: the upgrade tests then run the new migration on
each. Add a fixture for the new format alongside them (copy the newest one
and let the program upgrade it).
"""

import contextlib
import io
import json
import shutil
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from housemaint import __version__, migrate
from housemaint.check import run_checks
from housemaint.cli import main
from housemaint.store import Store

HERE = Path(__file__).parent
FIXTURE = HERE / "fixtures" / "data-v1"
GOLDEN = HERE / "golden"
LIST_DATES = ["2026-10-18", "2026-11-01", "2027-04-18"]
PACKET_DATES = ["2026-10-18", "2027-04-18"]


def fixture_copy(tmp: Path) -> Store:
    """A scratch copy of the frozen data folder."""
    shutil.copytree(FIXTURE, tmp / "data")
    return Store(tmp / "data")


def outputs(store: Store, tmp: Path) -> dict[str, str]:
    """What the golden files record: listings and LaTeX packets for fixed dates."""
    out = {}
    for d in LIST_DATES:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):  # upgrade notes
            main(["--data", str(store.root), "list", "--all", "--date", d])
        out[f"list-{d}.txt"] = buf.getvalue()
    for d in PACKET_DATES:
        path = tmp / f"packet-{d}.tex"
        with contextlib.redirect_stdout(io.StringIO()):
            main(["--data", str(store.root), "report", "--date", d, "--tex", "--out", str(path)])
        out[path.name] = path.read_text(encoding="utf-8")
    return out


class UpgradeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.store = fixture_copy(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_fixture_upgrades_and_checks_clean(self):
        migrate.migrate(self.store)
        self.assertEqual(migrate.data_version(self.store), migrate.DATA_VERSION)
        problems = run_checks(self.store)
        self.assertEqual([str(p) for p in problems if p.level == "error"], [])

    def test_printout_matches_golden(self):
        for name, text in outputs(self.store, self.tmp).items():
            with self.subTest(name):
                self.assertEqual(text, (GOLDEN / name).read_text(encoding="utf-8"),
                                 f"{name} changed; if intended, run this file with --update-golden")

    def test_every_frozen_format_reads_cleanly(self):
        for fixture in sorted(FIXTURE.parent.glob("data-v*")):
            with self.subTest(fixture.name):
                store = Store(self.tmp / fixture.name)
                shutil.copytree(fixture, store.root)
                migrate.migrate(store)
                self.assertEqual(migrate.data_version(store), migrate.DATA_VERSION)
                self.assertEqual([str(p) for p in run_checks(store) if p.level == "error"], [])
                self.assertEqual(store.get("P002").id, "P-HVAC01")     # the format 1 ID still works

    def test_versions_agree(self):
        meta = tomllib.loads((HERE.parent / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(meta["project"]["version"], __version__)


class MigrationTests(unittest.TestCase):
    """The upgrade machinery, with a made-up migration in place of the real ones."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.store = fixture_copy(self.tmp)
        self.calls = 0

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def add_field(self, root: Path) -> None:
        """Format 1 -> 2: every item gets "links": []."""
        self.calls += 1
        for p in (root / "items").glob("*.json"):
            d = json.loads(p.read_text(encoding="utf-8"))
            d.setdefault("links", [])
            p.write_text(json.dumps(d), encoding="utf-8")

    def test_upgrade_snapshots_then_migrates_once(self):
        with mock.patch.object(migrate, "DATA_VERSION", 2), \
                mock.patch.object(migrate, "MIGRATIONS", {1: self.add_field}):
            done = migrate.migrate(self.store)
            self.assertEqual(len(done), 2)                       # snapshot + one step
            self.assertEqual(migrate.data_version(self.store), 2)
            self.assertIn("links", json.loads((self.store.items_dir / "R001.json").read_text()))
            snap = next((self.store.root / ".snapshots").iterdir())
            self.assertNotIn("links", json.loads((snap / "items" / "R001.json").read_text()))
            self.assertTrue((snap / "enclosures" / "R001" / "quote.pdf").exists())
            self.assertEqual(migrate.migrate(self.store), [])   # second start: nothing to do
            self.assertEqual(self.calls, 1)

    def test_failed_step_leaves_version_for_a_retry(self):
        def broken(root):
            raise OSError("disk full")
        with mock.patch.object(migrate, "DATA_VERSION", 2), \
                mock.patch.object(migrate, "MIGRATIONS", {1: broken}):
            with self.assertRaises(OSError):
                migrate.migrate(self.store)
            self.assertEqual(migrate.data_version(self.store), 1)
            self.assertFalse((self.store.root / ".lock").exists())
        with mock.patch.object(migrate, "DATA_VERSION", 2), \
                mock.patch.object(migrate, "MIGRATIONS", {1: self.add_field}):
            migrate.migrate(self.store)
            self.assertEqual(migrate.data_version(self.store), 2)
        self.assertEqual(len(list((self.store.root / ".snapshots").iterdir())), 1)  # the untouched copy only
        self.assertNotIn("upgrading", self.store.raw_config())

    def test_newer_data_is_refused_untouched(self):
        self.store.set_config("data_version", migrate.DATA_VERSION + 1)
        before = {p: p.read_bytes() for p in self.store.root.rglob("*") if p.is_file()}
        with self.assertRaises(migrate.NewerDataError):
            migrate.migrate(self.store)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(main(["--data", str(self.store.root), "list"]), 1)
        self.assertIn("newer version", err.getvalue())
        self.assertEqual(before, {p: p.read_bytes() for p in self.store.root.rglob("*") if p.is_file()})
        problems = run_checks(self.store)
        self.assertTrue(any("newer" in p.message for p in problems if p.level == "error"))

    def test_format_2_gives_ongoing_tasks_typed_ids(self):
        old_enc = self.store.enclosures_dir / "P003"           # an ongoing task with a file attached
        old_enc.mkdir(parents=True)
        (old_enc / "manual.pdf").write_bytes(b"%PDF-1.4")
        path = self.store.items_dir / "P003.json"
        d = json.loads(path.read_text(encoding="utf-8"))
        d["enclosures"] = [{"title": "Manual", "file": "P003/manual.pdf", "added": "2026-10-04"}]
        path.write_text(json.dumps(d), encoding="utf-8")
        done = migrate.migrate(self.store)
        self.assertIn("P004 is now P-PLMB01 (Outdoor Faucet Winterization)", done)
        self.assertEqual(sorted(p.stem for p in self.store.items_dir.glob("P*.json")),
                         ["P-APPL01", "P-EXTR01", "P-HVAC01", "P-PLMB01"])
        dryer = self.store.get("p003")                          # the old ID still finds it
        self.assertEqual((dryer.id, dryer.enclosures[0].file), ("P-APPL01", "P-APPL01/manual.pdf"))
        self.assertTrue((self.store.enclosures_dir / "P-APPL01" / "manual.pdf").exists())
        self.assertEqual(self.store.next_id("P", "HVAC"), "P-HVAC02")
        self.assertEqual(run_checks(self.store), [])

    def test_format_2_resumes_after_an_interruption(self):
        real = migrate._typed_ongoing_ids
        shutil.copy(self.store.items_dir / "P002.json", self.tmp / "P002.json")
        real(self.store.root)                                   # ran, but the version wasn't written...
        shutil.copy(self.tmp / "P002.json", self.store.items_dir / "P002.json")  # ...and one old file survived
        migrate.migrate(self.store)
        self.assertEqual(sorted(p.stem for p in self.store.items_dir.glob("P*.json")),
                         ["P-APPL01", "P-EXTR01", "P-HVAC01", "P-PLMB01"])

    def test_types_guessed_from_titles(self):
        for title, code in [("Water Heater Flush", "PLMB"), ("Dishwasher filter", "APPL"),
                            ("Furnace Filter", "HVAC"), ("Test smoke detectors", "SAFE"),
                            ("Clean gutters", "EXTR"), ("Aerate lawn", "YARD"), ("Touch-up painting", "INTR"),
                            ("Exercise the GFCI outlets", "ELEC"), ("Something else", None)]:
            self.assertEqual(migrate.guess_type(title), code, title)

    def test_folder_without_a_version_is_format_1(self):
        cfg = self.store.raw_config()
        del cfg["data_version"]
        (self.store.root / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
        self.assertEqual(migrate.data_version(self.store), 1)

    def test_new_settings_take_their_defaults(self):
        with mock.patch.dict("housemaint.store.DEFAULT_CONFIG", {"new_setting": 7}):
            self.assertEqual(self.store.config()["new_setting"], 7)
        self.assertEqual(self.store.config()["summary_rows"]["R"], 15)

    def test_new_folder_starts_in_the_current_format(self):
        fresh = Store(self.tmp / "fresh")
        fresh.init()
        self.assertEqual(migrate.data_version(fresh), migrate.DATA_VERSION)


if __name__ == "__main__":
    if "--update-golden" in sys.argv:
        GOLDEN.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory() as t:
            for name, text in outputs(fixture_copy(Path(t)), Path(t)).items():
                (GOLDEN / name).write_text(text, encoding="utf-8")
                print(f"wrote tests/golden/{name}")
    else:
        unittest.main()
