"""As-needed tasks: no calendar, listed only while work is underway."""

import contextlib
import io
import shutil
import tempfile
import unittest
from datetime import date
from itertools import pairwise
from pathlib import Path

from housemaint import actions
from housemaint.cli import main
from housemaint.engine import evaluate, replay, upcoming
from housemaint.model import Item
from housemaint.schedule import AsNeeded, Interval, Schedule, parse_cli
from housemaint.store import Store

D = date


def windows(*ends):
    """Report windows (start, end] for consecutive report dates."""
    return list(pairwise(ends))


def painting(**events) -> Item:
    it = Item(id="P-HVAC01", title="Painting", origin=D(2026, 9, 1), schedule=AsNeeded())
    for when, (event, data) in sorted(events.items()):
        it.add_event(D.fromisoformat(when), event, **data)
    return it


def label(it, start, end):
    row = evaluate(it, start, end)
    return row.evolution if row else None


class AsNeededTests(unittest.TestCase):
    def test_schedule_round_trip_and_options(self):
        s = Schedule.from_dict({"type": "as_needed"})
        self.assertEqual((s.code, s.describe(), s.to_dict()), ("As Needed", "As needed", {"type": "as_needed"}))
        self.assertIsInstance(parse_cli(None, None, None, as_needed=True), AsNeeded)
        with self.assertRaises(ValueError):
            parse_cli(None, None, None, notice="2w", as_needed=True)
        with self.assertRaises(ValueError):
            parse_cli("Fa", None, None, as_needed=True)

    def test_listed_only_from_status_until_done(self):
        it = Item(id="P-HVAC01", title="Painting", origin=D(2026, 9, 1), schedule=AsNeeded())
        self.assertIsNone(label(it, D(2026, 10, 4), D(2026, 10, 18)))
        it.add_event(D(2026, 10, 20), "status", status="scheduling")
        self.assertIsNone(label(it, D(2026, 10, 4), D(2026, 10, 18)))
        self.assertEqual(label(it, D(2026, 10, 18), D(2026, 11, 1)), "Scheduling")
        self.assertEqual(label(it, D(2027, 6, 1), D(2027, 6, 15)), "Scheduling")   # never overdue
        self.assertFalse(evaluate(it, D(2027, 6, 1), D(2027, 6, 15)).overdue)
        it.add_event(D(2027, 6, 10), "completed", result="Hallway touched up")
        self.assertEqual(label(it, D(2027, 6, 1), D(2027, 6, 15)), "Completed")
        self.assertIsNone(label(it, D(2027, 6, 15), D(2027, 6, 29)))
        s = replay(it, D(2027, 7, 1))
        self.assertEqual([(p.label, p.result) for p in s.done], [("Needed 10/20/2026", "Hallway touched up")])
        self.assertEqual(upcoming(it, D(2027, 7, 1)), [])

    def test_done_without_starting_counts_as_a_round(self):
        it = painting(**{"2026-10-12": ("completed", {})})
        self.assertEqual(label(it, D(2026, 10, 4), D(2026, 10, 18)), "Completed")
        self.assertEqual(replay(it, D(2026, 10, 18)).done[0].label, "Needed 10/12/2026")

    def test_reopened_round_shows_needed_afterwards(self):
        it = painting(**{"2026-10-12": ("completed", {}), "2026-10-20": ("reopened", {})})
        self.assertEqual(label(it, D(2026, 10, 18), D(2026, 11, 1)), "Reopened")
        self.assertEqual(label(it, D(2026, 11, 1), D(2026, 11, 15)), "Needed")

    def test_delay_and_defer_an_open_round(self):
        it = painting(**{"2026-10-12": ("status", {"status": "in_progress"}),
                         "2026-10-13": ("delayed", {"until": "2026-11-10"})})
        self.assertEqual(label(it, D(2026, 10, 4), D(2026, 10, 18)), "Delayed 11/10")
        self.assertIsNone(label(it, D(2026, 10, 18), D(2026, 11, 1)))
        self.assertEqual(label(it, D(2026, 11, 1), D(2026, 11, 15)), "In Progress")  # status wins
        it = painting(**{"2026-10-12": ("status", {"status": "in_progress"}),
                         "2026-10-13": ("deferred", {}), "2027-03-01": ("resumed", {})})
        self.assertIsNone(label(it, D(2027, 2, 14), D(2027, 2, 28)))
        self.assertEqual(label(it, D(2027, 2, 28), D(2027, 3, 14)), "In Progress")  # carries on
        self.assertEqual(replay(it, D(2027, 3, 14)).round.label, "Needed 10/12/2026")

    def test_switching_schedules(self):
        it = Item(id="P-HVAC01", title="Gutters", origin=D(2026, 1, 1), schedule=Interval(90, "days"))
        it.add_event(D(2026, 7, 20), "completed")
        it.reschedule(AsNeeded(), D(2026, 10, 1))          # nothing underway: the round goes
        self.assertIsNone(replay(it, D(2026, 10, 2)).round)
        it = Item(id="P-HVAC01", title="Gutters", origin=D(2026, 1, 1), schedule=Interval(90, "days"))
        it.add_event(D(2026, 7, 20), "completed")
        it.add_event(D(2026, 9, 30), "status", status="in_progress")
        it.reschedule(AsNeeded(), D(2026, 10, 1))          # underway: it stays open
        self.assertEqual(label(it, D(2026, 9, 20), D(2026, 10, 4)), "In Progress")
        it.reschedule(Interval(60, "days"), D(2026, 10, 5))  # and back: due 60 days after 07/20
        self.assertEqual(replay(it, D(2026, 10, 6)).round.due, D(2026, 9, 18))


class AsNeededActionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.store = Store(self.tmp / "data")
        self.store.init()
        actions.create_item(self.store, "P", "Painting", D(2026, 10, 9), AsNeeded(), today=D(2026, 10, 9),
                            type_code="INTR")

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_skip_needs_an_open_round(self):
        with self.assertRaises(ValueError):
            actions.record_event(self.store, "P-INTR01", "skip", D(2026, 10, 10))
        actions.set_status(self.store, "P-INTR01", "scheduling", D(2026, 10, 10))
        it = actions.record_event(self.store, "P-INTR01", "skip", D(2026, 10, 11), log="Not needed after all")
        self.assertTrue(replay(it, D(2026, 10, 12)).done[0].skipped)

    def test_reschedule_keeps_notice_only_where_it_applies(self):
        def run(*args):
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                code = main(["--data", str(self.store.root), *args, "--date", "2026-10-10"])
            return code, self.store.get("P-INTR01").schedule.to_dict()
        yearly = {"type": "interval", "every": 1, "unit": "years", "notice_days": 30}
        self.assertEqual(run("reschedule", "P-INTR01", "--every", "1y", "--notice", "30d"), (0, yearly))
        self.assertEqual(run("reschedule", "P-INTR01", "--every", "2y"), (0, {**yearly, "every": 2}))   # kept
        self.assertEqual(run("reschedule", "P-INTR01", "--as-needed"), (0, {"type": "as_needed"}))
        self.assertEqual(run("notice", "P-INTR01", "14d"), (1, {"type": "as_needed"}))


if __name__ == "__main__":
    unittest.main()
