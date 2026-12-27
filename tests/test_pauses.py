"""Early notice, defer/delay/resume, skipping rounds, and corrections."""

import shutil
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from housemaint.check import run_checks
from housemaint.cli import main
from housemaint.engine import build_summary, evaluate, replay
from housemaint.model import Item
from housemaint.schedule import Annual, Interval, Seasonal, parse_days
from housemaint.store import ReportRecord, Store


class NoticeTests(unittest.TestCase):
    def test_parse_days(self):
        self.assertEqual([parse_days(x) for x in ("21", "21d", "4w", "1mo")], [21, 21, 28, 30])
        with self.assertRaises(ValueError):
            parse_days("1y")

    def test_seasonal_listed_early_with_starts_label(self):
        it = Item(id="P-YARD20", title="HVAC", origin=date(2026, 1, 1),
                  schedule=Seasonal(["fall"]).with_notice(28))
        it.add_event(date(2025, 10, 1), "completed")  # last fall's round
        # Without notice the fall round would first show on the 09/27 report; with 4 weeks it
        # shows from 08/24 (09/21 - 28 days) as "Starts 09/21".
        self.assertIsNone(evaluate(it, date(2026, 8, 9), date(2026, 8, 23)))
        row = evaluate(it, date(2026, 8, 23), date(2026, 9, 6))
        self.assertEqual((row.evolution, row.round.label), ("Starts 09/21", "Fall 2026"))
        row = evaluate(it, date(2026, 9, 20), date(2026, 10, 4))
        self.assertEqual(row.evolution, "Due")

    def test_completing_in_the_notice_period_closes_that_round(self):
        it = Item(id="P-YARD20", title="HVAC", origin=date(2026, 1, 1),
                  schedule=Seasonal(["fall", "spring"]).with_notice(28))
        it.add_event(date(2025, 10, 1), "completed")      # fall 2025
        it.add_event(date(2026, 4, 1), "completed")       # spring 2026
        it.add_event(date(2026, 9, 1), "completed")       # fall 2026, done early (still summer)
        self.assertEqual(evaluate(it, date(2026, 8, 23), date(2026, 9, 6)).evolution, "Completed")
        self.assertIsNone(evaluate(it, date(2026, 9, 20), date(2026, 10, 4)))   # not due again
        row = evaluate(it, date(2027, 2, 14), date(2027, 2, 28))                # spring, 4 wks early
        self.assertEqual((row.evolution, row.round.label), ("Starts 03/21", "Spring 2027"))

    def test_dated_notice_longer_than_report_period(self):
        it = Item(id="P-YARD21", title="Leaf cleanup", origin=date(2026, 1, 1), schedule=Annual(11, 1).with_notice(42))
        # 11/01 less six weeks is 09/20.
        self.assertIsNone(evaluate(it, date(2026, 9, 5), date(2026, 9, 19)))
        self.assertEqual(evaluate(it, date(2026, 9, 6), date(2026, 9, 20)).evolution, "Due 11/01")
        # A short notice never hides a round past the report before it's due.
        it2 = Item(id="P-YARD22", title="x", origin=date(2026, 1, 1), schedule=Annual(11, 1).with_notice(3))
        self.assertIsNotNone(evaluate(it2, date(2026, 10, 4), date(2026, 10, 18)))

    def test_notice_round_trips(self):
        s = Interval(90, "days").with_notice(21)
        self.assertEqual(s.to_dict()["notice_days"], 21)
        self.assertIn("listed 3 weeks early", s.describe())


class PauseTests(unittest.TestCase):
    def repair(self):
        return Item(id="R020", title="Deck supports", origin=date(2026, 9, 1))

    def test_defer_shows_once_then_off_until_resumed(self):
        it = self.repair()
        it.add_event(date(2026, 10, 10), "deferred")
        row = evaluate(it, date(2026, 10, 4), date(2026, 10, 18))
        self.assertEqual(row.evolution, "Deferred")
        self.assertIsNone(evaluate(it, date(2026, 10, 18), date(2027, 3, 1)))
        self.assertEqual(replay(it, date(2027, 3, 1)).active_pause.kind, "deferred")
        it.add_event(date(2027, 3, 5), "resumed")
        self.assertEqual(evaluate(it, date(2027, 3, 1), date(2027, 3, 15)).evolution, "Resumed")
        self.assertEqual(evaluate(it, date(2027, 3, 15), date(2027, 3, 29)).evolution, "No Change")

    def test_delay_comes_back_by_itself(self):
        it = self.repair()
        it.add_event(date(2026, 10, 10), "delayed", until="2026-12-01")
        self.assertEqual(evaluate(it, date(2026, 10, 4), date(2026, 10, 18)).evolution, "Delayed 12/01")
        self.assertIsNone(evaluate(it, date(2026, 11, 15), date(2026, 11, 29)))
        self.assertEqual(evaluate(it, date(2026, 11, 29), date(2026, 12, 13)).evolution, "Resumed")

    def test_completing_a_deferred_item_closes_it(self):
        it = self.repair()
        it.add_event(date(2026, 10, 10), "deferred")
        it.add_event(date(2026, 11, 2), "completed")
        self.assertEqual(evaluate(it, date(2026, 11, 1), date(2026, 11, 15)).evolution, "Completed")
        it.add_event(date(2026, 11, 20), "reopened")       # the deferral ended when it was done
        self.assertEqual(evaluate(it, date(2026, 11, 15), date(2026, 11, 29)).evolution, "Reopened")
        self.assertIsNone(replay(it, date(2026, 11, 29)).active_pause)

    def filter_task(self):
        it = Item(id="P-YARD20", title="Filter", origin=date(2026, 1, 1), schedule=Interval(90, "days"))
        it.add_event(date(2026, 7, 20), "completed")  # next due 10/18
        return it

    def test_delay_postpones_the_round(self):
        it = self.filter_task()
        it.add_event(date(2026, 10, 10), "delayed", until="2026-11-15")
        self.assertEqual(evaluate(it, date(2026, 10, 4), date(2026, 10, 18)).evolution, "Delayed 11/15")
        self.assertIsNone(evaluate(it, date(2026, 10, 18), date(2026, 11, 1)))
        row = evaluate(it, date(2026, 11, 1), date(2026, 11, 15))
        self.assertEqual((row.evolution, row.overdue, row.round.due), ("Resumed", False, date(2026, 11, 29)))
        self.assertEqual(evaluate(it, date(2026, 11, 15), date(2026, 11, 29)).evolution, "Due 11/29")
        self.assertTrue(evaluate(it, date(2026, 11, 29), date(2026, 12, 13)).overdue)

    def test_deferred_round_doesnt_come_back_as_a_backlog(self):
        it = self.filter_task()
        it.add_event(date(2026, 10, 10), "deferred")
        self.assertIsNone(evaluate(it, date(2027, 1, 1), date(2027, 6, 1)))  # no repeats while deferred
        it.add_event(date(2027, 6, 2), "resumed")
        row = evaluate(it, date(2027, 6, 1), date(2027, 6, 14))
        # The 10/18 round's deadline had passed, so the schedule restarts on the resume date,
        # with a report period of grace instead of coming back overdue.
        self.assertEqual((row.evolution, row.overdue, row.round.due), ("Resumed", False, date(2027, 6, 16)))
        self.assertTrue(evaluate(it, date(2027, 6, 14), date(2027, 6, 28)).overdue)

    def test_skip_closes_round_without_completing(self):
        it = self.filter_task()
        it.add_event(date(2026, 10, 12), "skipped", result="Furnace off for renovation")
        row = evaluate(it, date(2026, 10, 4), date(2026, 10, 18))
        self.assertEqual(row.evolution, "Skipped")
        self.assertTrue(row.past_rounds[-1].skipped)
        row = evaluate(it, date(2026, 12, 20), date(2027, 1, 3))  # 90 days after the skip
        self.assertEqual(row.evolution, "Due 01/10")

    def test_seasonal_defer_then_resume_in_same_season_keeps_round(self):
        it = Item(id="P-YARD21", title="HVAC", origin=date(2026, 9, 25), schedule=Seasonal(["fall"]))
        it.add_event(date(2026, 10, 1), "deferred")
        it.add_event(date(2026, 11, 3), "resumed")
        row = evaluate(it, date(2026, 11, 1), date(2026, 11, 15))
        self.assertEqual((row.evolution, row.round.label), ("Resumed", "Fall 2026"))


class CorrectionTests(unittest.TestCase):
    def item(self):
        it = Item(id="R020", title="Deck", origin=date(2026, 9, 1))
        it.add_log(date(2026, 9, 5), "Measured joists")
        it.add_log(date(2026, 9, 2), "Found rot")
        it.add_event(date(2026, 10, 1), "completed")
        return it

    def test_log_numbered_by_date(self):
        it = self.item()
        msg = it.correct_log(1, date(2026, 10, 9), text="Found rot at post 3")
        self.assertIn("Found rot", msg)
        self.assertEqual(it.sorted_log()[0].entry, "Found rot at post 3")
        it.correct_log(2, date(2026, 10, 9), when=date(2026, 9, 6))
        self.assertEqual(it.sorted_log()[1].date, date(2026, 9, 6))
        it.correct_log(1, date(2026, 10, 9), delete=True)
        self.assertEqual(len(it.log), 1)
        self.assertEqual(sum(e.event == "corrected" for e in it.history), 3)

    def test_deleting_a_wrong_completion_reopens(self):
        it = self.item()
        self.assertIsNone(evaluate(it, date(2026, 10, 4), date(2026, 10, 18)))
        it.correct_event(1, date(2026, 10, 9), delete=True)
        self.assertEqual(evaluate(it, date(2026, 10, 4), date(2026, 10, 18)).evolution, "No Change")

    def test_correcting_completion_date_moves_next_round(self):
        it = Item(id="P-YARD20", title="Filter", origin=date(2026, 1, 1), schedule=Interval(90, "days"))
        it.add_event(date(2026, 7, 20), "completed")
        it.correct_event(1, date(2026, 10, 9), when=date(2026, 8, 20))
        row = evaluate(it, date(2026, 11, 1), date(2026, 11, 15))
        self.assertEqual(row.evolution, "Due 11/18")

    def test_bad_corrections_are_refused(self):
        it = self.item()
        with self.assertRaises(ValueError):
            it.correct_log(5, date(2026, 10, 9), text="x")
        with self.assertRaises(ValueError):
            it.correct_log(1, date(2026, 10, 9))  # nothing to change
        it.add_event(date(2026, 10, 2), "delayed", until="2026-11-01")
        with self.assertRaises(ValueError):
            it.correct_event(2, date(2026, 10, 9), until="2026-09-01")


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.data = self.tmp / "data"
        self.store = Store(self.data)
        self.store.init()
        self.store.save(Item(id="R001", title="Deck", origin=date(2026, 9, 1)))
        self.store.save(Item(id="P-HVAC01", title="Filter", origin=date(2026, 9, 1), schedule=Interval(90, "days")))

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def run_cli(self, *args):
        with mock.patch("sys.stdout"), mock.patch("sys.stderr"):
            return main(["--data", str(self.data), *args])

    def test_commands(self):
        self.assertEqual(self.run_cli("delay", "R001", "--until", "12/01/26", "--date", "10/10/26"), 0)
        with self.assertRaises(SystemExit):                                         # --until is required
            self.run_cli("delay", "R001", "--date", "10/10/26")
        self.assertEqual(self.run_cli("resume", "R001", "--date", "10/12/26"), 0)
        self.assertEqual(self.run_cli("resume", "R001", "--date", "10/13/26"), 1)  # not paused
        self.assertEqual(self.run_cli("skip", "R001"), 1)                          # P only
        self.assertEqual(self.run_cli("reopen", "R001"), 1)                        # nothing to reopen
        self.assertEqual(self.run_cli("complete", "R001", "--date", "10/14/26"), 0)
        self.assertEqual(self.run_cli("reopen", "R001", "--date", "10/15/26"), 0)
        self.assertEqual(self.run_cli("notice", "P-HVAC01", "3w"), 0)
        self.assertEqual(self.store.get("P-HVAC01").schedule.notice, 21)
        self.assertEqual(self.run_cli("reschedule", "P-HVAC01", "--every", "60d"), 0)
        self.assertEqual(self.store.get("P-HVAC01").schedule.notice, 21)               # kept
        self.assertEqual(self.run_cli("log", "R001", "Typo here", "--date", "10/11/26"), 0)
        self.assertEqual(self.run_cli("correct", "R001", "log", "1", "--text", "Fixed"), 0)
        self.assertEqual(self.store.get("R001").log[0].entry, "Fixed")
        self.assertEqual(self.run_cli("correct", "R001", "origin", "--date", "08/30/26"), 0)
        self.assertEqual(self.store.get("R001").origin, date(2026, 8, 30))
        errors = [p for p in run_checks(self.store, today=date(2026, 10, 9)) if p.level == "error"]
        self.assertEqual(errors, [])

    def test_enclosure_removal_keeps_file(self):
        src = self.tmp / "receipt.pdf"
        src.write_bytes(b"%PDF-1.4\n")
        self.assertEqual(self.run_cli("enclose", "R001", str(src)), 0)
        self.assertEqual(self.run_cli("correct", "R001", "enclosure", "1", "--delete"), 0)
        self.assertEqual(self.store.get("R001").enclosures, [])
        self.assertTrue((self.data / "enclosures" / "_removed" / "R001-receipt.pdf").exists())

    def test_paused_items_reported_off_summary(self):
        self.run_cli("defer", "R001", "--date", "10/01/26")
        self.store.save_report(ReportRecord(date(2026, 10, 4), issued="2026-10-04T00:00:00"))
        s = build_summary(self.store, date(2026, 10, 18))
        self.assertNotIn("R001", [r.item.id for r in s.rows()])
        self.assertEqual([i.id for i, _ in s.paused], ["R001"])


if __name__ == "__main__":
    unittest.main()
