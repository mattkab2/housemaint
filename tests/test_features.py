"""Schedules, round history, summary overflow, locking, versioning and checks."""

import json
import os
import shutil
import socket
import tempfile
import threading
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from housemaint import store as store_mod
from housemaint.check import run_checks
from housemaint.engine import Section, evaluate
from housemaint.layout import COLUMN_UNITS, paginate
from housemaint.model import CATEGORIES, Item
from housemaint.schedule import (
    Annual,
    Interval,
    Schedule,
    Seasonal,
    add_months,
    parse_cli,
)
from housemaint.store import LockError, Store


class ScheduleTests(unittest.TestCase):
    def test_add_months_clamps_day(self):
        self.assertEqual(add_months(date(2026, 1, 31), 1), date(2026, 2, 28))
        self.assertEqual(add_months(date(2026, 11, 15), 3), date(2027, 2, 15))

    def test_parse(self):
        self.assertEqual(Interval.parse("90d").to_dict(), {"type": "interval", "every": 90, "unit": "days"})
        self.assertEqual(Interval.parse("3 mo").code, "Every 3mo")
        self.assertEqual(Annual.parse("04/01").code, "Yearly 04/01")
        self.assertEqual(parse_cli("Fa/Sp", None, None).code, "Fa/Sp")
        with self.assertRaises(ValueError):
            parse_cli("Fa", "90d", None)
        with self.assertRaises(ValueError):
            Interval.parse("ninety days")

    def test_round_trip_and_legacy_format(self):
        for sched in (Seasonal(["fall"]), Interval(2, "weeks", date(2026, 11, 1)), Annual(2, 29)):
            self.assertEqual(Schedule.from_dict(sched.to_dict()).to_dict(), sched.to_dict())
        self.assertEqual(Schedule.from_dict({"seasons": ["fall"]}).kind, "seasonal")

    def test_interval_rounds(self):
        s = Interval(90, "days")
        r = s.next_round(date(2026, 7, 20), lead=14)
        self.assertEqual((r.due, r.opens, r.deadline), (date(2026, 10, 18), date(2026, 10, 4), date(2026, 10, 18)))
        self.assertEqual(r.short_status(date(2026, 10, 10)), "Due 10/18")

    def test_annual_counts_early_completion(self):
        s = Annual(4, 1)
        self.assertEqual(s.first_round(date(2026, 10, 9), 14).due, date(2027, 4, 1))
        # Done a week early: that round counts, next is a year later.
        self.assertEqual(s.next_round(date(2027, 3, 25), 14).due, date(2028, 4, 1))
        # Done late (overdue): next is the coming April.
        self.assertEqual(s.next_round(date(2027, 9, 1), 14).due, date(2028, 4, 1))


class RecurringEngineTests(unittest.TestCase):
    def filter_item(self):
        it = Item(id="P-HVAC10", title="Filter", origin=date(2026, 7, 1), schedule=Interval(90, "days"))
        it.add_event(date(2026, 7, 20), "completed", result="baseline")
        it.add_log(date(2026, 7, 20), "Old filter moderately dirty")
        return it

    def test_listed_on_the_last_report_before_due(self):
        it = self.filter_item()  # due 10/18
        self.assertIsNone(evaluate(it, date(2026, 9, 20), date(2026, 10, 3)))
        row = evaluate(it, date(2026, 10, 4), date(2026, 10, 18))
        self.assertEqual((row.evolution, row.overdue), ("Due 10/18", False))
        row = evaluate(it, date(2026, 10, 18), date(2026, 11, 1))
        self.assertEqual((row.evolution, row.overdue), ("Overdue", True))

    def test_round_history_and_current_round_log(self):
        it = self.filter_item()
        it.add_log(date(2026, 10, 20), "Bought filters")
        it.add_event(date(2026, 10, 22), "completed", result="Swapped")
        row = evaluate(it, date(2026, 10, 18), date(2026, 11, 1))
        self.assertEqual(row.evolution, "Completed")
        self.assertEqual([p.result for p in row.past_rounds], ["baseline", "Swapped"])
        self.assertEqual(row.log_since, date(2026, 7, 20))  # this round's log starts after the baseline
        # Next round is 90 days after 10/22.
        self.assertIsNone(evaluate(it, date(2026, 11, 1), date(2026, 11, 15)))
        row = evaluate(it, date(2027, 1, 3), date(2027, 1, 17))
        self.assertEqual(row.evolution, "Due 01/20")
        self.assertEqual(row.log_since, date(2026, 10, 22))

    def test_reopen_restores_the_round(self):
        it = self.filter_item()
        it.add_event(date(2026, 10, 10), "completed")
        it.add_event(date(2026, 10, 11), "reopened")
        row = evaluate(it, date(2026, 10, 4), date(2026, 10, 18))
        self.assertEqual((row.evolution, row.round.due), ("Reopened", date(2026, 10, 18)))
        self.assertEqual(len(row.past_rounds), 1)
        self.assertEqual(evaluate(it, date(2026, 10, 18), date(2026, 11, 1)).evolution, "Overdue")


class LayoutTests(unittest.TestCase):
    def sections(self):
        mins = {"R": 15, "Q": 11, "P": 13}
        return {p: Section(c, min_rows=mins[p]) for p, c in CATEGORIES.items() if c.biweekly}

    def cells(self, nr, nq, np_):
        mk = lambda p, n: [[f"{p}{i:03d}", "t", "e", "x"] for i in range(n)]
        return {"R": mk("R", nr), "Q": mk("Q", nq), "P": mk("P", np_)}

    def test_single_page_pads_to_minimums(self):
        pages = paginate(self.sections(), self.cells(12, 5, 3))
        self.assertEqual(len(pages), 1)
        self.assertEqual([len(t.rows) for t in pages[0].left], [15, 11])
        self.assertEqual(len(pages[0].right[0].rows), 13)

    def test_crowded_page_gives_up_empty_rows_first(self):
        pages = paginate(self.sections(), self.cells(20, 4, 3))
        self.assertEqual(len(pages), 1)
        r, q = pages[0].left
        self.assertEqual(len(r.rows) + len(q.rows), COLUMN_UNITS - 5)
        self.assertEqual(sum(c is None for c in (x.cells for x in r.rows)), 1)

    def test_overflow_continues_on_new_page(self):
        pages = paginate(self.sections(), self.cells(40, 6, 25))
        self.assertEqual(len(pages), 2)
        printed = [row.cells[0] for pg in pages for t in pg.left + pg.right for row in t.rows if row.cells]
        self.assertEqual(len(printed), 71)                      # every item exactly once
        self.assertEqual(len(set(printed)), 71)
        self.assertTrue(pages[1].continued and not pages[1].notes)
        self.assertTrue(any(t.continued for t in pages[1].left + pages[1].right))


class StoreFeatureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.store = Store(self.tmp / "data")
        self.store.init()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_lock_blocks_second_writer_and_clears_stale(self):
        with mock.patch.object(store_mod, "LOCK_TIMEOUT", 0.3):
            with self.store.lock(), self.assertRaises(LockError), self.store.lock():
                pass
            self.assertFalse((self.store.root / ".lock").exists())
            (self.store.root / ".lock").write_text("old")
            with mock.patch.object(store_mod, "LOCK_STALE", -1), self.store.lock():
                pass

    @unittest.skipUnless(Path("/proc/self/stat").exists(), "needs Linux /proc")
    def test_check_waits_for_a_change_in_progress(self):
        lock = self.store.root / ".lock"
        holder = f"{socket.gethostname()} pid {os.getpid()} start {store_mod._start_time(os.getpid())} at now\n"
        lock.write_text(holder)
        timer = threading.Timer(0.3, lock.unlink)
        timer.start()
        self.assertEqual([p for p in run_checks(self.store) if p.where == ".lock"], [])
        timer.join()
        lock.write_text(holder)
        with mock.patch("housemaint.check.LOCK_TIMEOUT", 0):
            self.assertEqual([p.level for p in run_checks(self.store) if p.where == ".lock"], ["error"])

    def test_lock_left_by_a_stopped_program_is_cleared_at_once(self):
        import socket
        lock = self.store.root / ".lock"
        with mock.patch.object(store_mod, "LOCK_TIMEOUT", 0.3):
            # e.g. the add-on was restarted mid-change: same machine, process gone
            lock.write_text(f"{socket.gethostname()} pid 999999999 start 1 at 2026-10-09 20:00:00\n")
            with self.store.lock():
                self.assertIn(f"pid {os.getpid()} ", lock.read_text())
                with self.assertRaises(LockError), self.store.lock():  # a live holder still blocks
                    pass
            lock.write_text("other-pc pid 4 start 1 at 2026-10-09 20:00:00\n")  # over Samba
            with self.assertRaises(LockError), self.store.lock():
                pass

    @unittest.skipUnless(shutil.which("git"), "git not installed")
    def test_git_commit_per_change(self):
        self.store.init(git=True)
        self.store.save(Item(id="R001", title="Deck", origin=date(2026, 9, 1)))
        self.assertTrue(self.store.commit("R001: created"))
        log = self.store._git("log", "--format=%s").stdout.splitlines()
        self.assertEqual(log, ["R001: created", "Start maintenance records"])
        self.assertTrue(self.store.commit("nothing new"))  # no empty commits
        self.assertEqual(len(self.store._git("log", "--format=%s").stdout.splitlines()), 2)

    def test_check_reports_every_problem(self):
        self.store.save(Item(id="R001", title="Deck", origin=date(2026, 9, 1)))
        (self.store.items_dir / "R002.json").write_text("{ not json", encoding="utf-8")
        good = Item(id="R003", title="Gutter", origin=date(2026, 9, 1)).to_dict()
        (self.store.items_dir / "R004.json").write_text(json.dumps(good), encoding="utf-8")
        it = Item(id="R005", title="Door", origin=date(2026, 9, 1))
        it.enclosures.append(store_mod.Enclosure("Gone", "R005/gone.pdf", date(2026, 9, 1)))
        it.add_log(date(2062, 1, 1), "typo year")
        self.store.save(it)
        problems = run_checks(self.store, today=date(2026, 10, 9))
        text = "\n".join(map(str, problems))
        self.assertIn("items/R002.json", text)
        self.assertIn("not valid JSON", text)
        self.assertIn("contains item R003", text)
        self.assertIn("missing from enclosures", text)
        self.assertIn("far in the future", text)

    def test_issue_refuses_when_data_is_broken(self):
        from housemaint.cli import main
        (self.store.items_dir / "R002.json").write_text("{ not json", encoding="utf-8")
        with mock.patch("sys.stderr"):
            code = main(["--data", str(self.store.root), "issue", "--date", "2026-10-18"])
        self.assertEqual(code, 1)
        self.assertFalse((self.store.reports_dir / "2026-10-18.json").exists())

    def test_check_passes_on_clean_folder(self):
        self.store.save(Item(id="R001", title="Deck", origin=date(2026, 9, 1)))
        errors = [p for p in run_checks(self.store, today=date(2026, 10, 9)) if p.level == "error"]
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
