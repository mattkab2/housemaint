import shutil
import tempfile
import unittest
from datetime import date
from pathlib import Path
from typing import ClassVar

from housemaint.engine import build_summary, evaluate
from housemaint.migrate import migrate
from housemaint.model import Item
from housemaint.schedule import Seasonal
from housemaint.seasons import Occurrence, first_scheduled, season_of
from housemaint.store import ReportRecord, Store


class SeasonTests(unittest.TestCase):
    def test_boundaries_on_the_21st(self):
        self.assertEqual(season_of(date(2026, 3, 20)), Occurrence.of("winter", 2025))
        self.assertEqual(season_of(date(2026, 3, 21)), Occurrence.of("spring", 2026))
        self.assertEqual(season_of(date(2026, 6, 21)), Occurrence.of("summer", 2026))
        self.assertEqual(season_of(date(2026, 9, 21)), Occurrence.of("fall", 2026))
        self.assertEqual(season_of(date(2026, 12, 21)), Occurrence.of("winter", 2026))
        self.assertEqual(season_of(date(2027, 1, 5)), Occurrence.of("winter", 2026))

    def test_occurrence_span_and_label(self):
        w = Occurrence.of("winter", 2026)
        self.assertEqual((w.start, w.end), (date(2026, 12, 21), date(2027, 3, 20)))
        self.assertEqual(w.label, "Winter 2026–27")
        self.assertEqual(Occurrence.of("fall", 2026).end, date(2026, 12, 20))

    def test_first_scheduled(self):
        spring = Occurrence.of("spring", 2027)
        self.assertEqual(first_scheduled(Occurrence.of("winter", 2026), ["fall", "spring"]), spring)
        self.assertEqual(first_scheduled(spring, ["spring"]), spring)
        self.assertIsNone(first_scheduled(spring, []))


W = (date(2026, 10, 4), date(2026, 10, 18))  # report window (10/04, 10/18]


class OneOffTests(unittest.TestCase):
    def item(self, **kw):
        return Item(id="R020", title="Test", origin=date(2026, 5, 1), **kw)

    def test_no_change(self):
        self.assertEqual(evaluate(self.item(), *W).evolution, "No Change")

    def test_created_in_window(self):
        it = Item(id="R020", title="Test", origin=date(2026, 10, 10))
        self.assertEqual(evaluate(it, *W).evolution, "Created")

    def test_not_listed_before_origin(self):
        it = Item(id="R020", title="Test", origin=date(2026, 10, 30))
        self.assertIsNone(evaluate(it, *W))

    def test_updated_by_log_entry(self):
        it = self.item()
        it.add_log(date(2026, 10, 12), "Measured")
        self.assertEqual(evaluate(it, *W).evolution, "Updated")
        it2 = self.item()
        it2.add_log(date(2026, 10, 4), "On the boundary belongs to the previous report")
        self.assertEqual(evaluate(it2, *W).evolution, "No Change")

    def test_renamed_beats_updated(self):
        it = self.item()
        it.add_log(date(2026, 10, 12), "Measured")
        it.rename(date(2026, 10, 12), "Better title")
        self.assertEqual(evaluate(it, *W).evolution, "Renamed")
        self.assertEqual(it.history[-1].data["from"], "Test")

    def test_completed_shows_once_then_drops_off(self):
        it = self.item()
        it.add_event(date(2026, 10, 15), "completed")
        row = evaluate(it, *W)
        self.assertEqual((row.evolution, row.closed_on), ("Completed", date(2026, 10, 15)))
        self.assertIsNone(evaluate(it, date(2026, 10, 18), date(2026, 11, 1)))

    def test_reopen_undoes_completion(self):
        it = self.item()
        it.add_event(date(2026, 10, 10), "completed")
        it.add_event(date(2026, 10, 12), "reopened")
        self.assertEqual(evaluate(it, *W).evolution, "Reopened")
        self.assertEqual(evaluate(it, date(2026, 10, 18), date(2026, 11, 1)).evolution, "No Change")

    def test_reopen_after_dropping_off_brings_it_back(self):
        it = self.item()
        it.add_event(date(2026, 9, 1), "completed")
        self.assertIsNone(evaluate(it, *W))
        it.add_event(date(2026, 10, 25), "reopened")
        self.assertEqual(evaluate(it, date(2026, 10, 18), date(2026, 11, 1)).evolution, "Reopened")

    def test_reopen_with_nothing_to_reopen_changes_nothing(self):
        it = self.item()
        it.add_event(date(2026, 10, 12), "reopened")
        self.assertEqual(evaluate(it, *W).evolution, "No Change")

    def test_cancelled(self):
        it = self.item()
        it.add_event(date(2026, 10, 10), "cancelled")
        self.assertEqual(evaluate(it, *W).evolution, "Cancelled")


class SeasonalTests(unittest.TestCase):
    def item(self, seasons=("fall", "spring"), origin=date(2026, 9, 25)):
        return Item(id="P-YARD20", title="Gutters", origin=origin, schedule=Seasonal(list(seasons)))

    def test_due_in_season(self):
        row = evaluate(self.item(), *W)
        self.assertEqual((row.evolution, row.overdue, row.round.label), ("Due", False, "Fall 2026"))

    def test_hidden_out_of_season(self):
        it = self.item(seasons=["summer"], origin=date(2026, 9, 22))
        self.assertIsNone(evaluate(it, *W))  # next round is Summer 2027

    def test_status_then_completion_then_next_season(self):
        it = self.item()
        it.add_event(date(2026, 10, 6), "status", status="scheduling")
        self.assertEqual(evaluate(it, *W).evolution, "Scheduling")
        it.add_event(date(2026, 10, 14), "completed")
        self.assertEqual(evaluate(it, *W).evolution, "Completed")
        # Off the report for the rest of fall and winter ...
        self.assertIsNone(evaluate(it, date(2026, 10, 18), date(2026, 11, 1)))
        self.assertIsNone(evaluate(it, date(2027, 3, 7), date(2027, 3, 20)))
        # ... back when spring starts, with the status reset.
        row = evaluate(it, date(2027, 3, 20), date(2027, 3, 21))
        self.assertEqual((row.evolution, row.round.label), ("Due", "Spring 2027"))

    def test_overdue_until_done_then_next_scheduled_season(self):
        it = self.item(seasons=["fall"], origin=date(2025, 9, 1))
        # Fall 2025 was never done: still listed in spring 2026, overdue.
        row = evaluate(it, date(2026, 4, 1), date(2026, 4, 15))
        self.assertEqual((row.evolution, row.overdue, row.round.label), ("Overdue", True, "Fall 2025"))
        it.add_event(date(2026, 4, 10), "status", status="in_progress")
        row = evaluate(it, date(2026, 4, 1), date(2026, 4, 15))
        self.assertEqual((row.evolution, row.overdue), ("In Progress", True))
        it.add_event(date(2026, 4, 20), "completed")
        self.assertEqual(evaluate(it, date(2026, 4, 15), date(2026, 4, 29)).evolution, "Completed")
        self.assertIsNone(evaluate(it, date(2026, 8, 1), date(2026, 8, 15)))
        row = evaluate(it, date(2026, 9, 20), date(2026, 10, 4))
        self.assertEqual((row.evolution, row.round.label), ("Due", "Fall 2026"))


class ImportedDataTests(unittest.TestCase):
    """The imported data, upgraded to the current format, must reproduce the
    LibreOffice summaries (05/29-10/04/2026). Ongoing tasks have new IDs now
    (P002 -> P-HVAC01) and sort by type; the old IDs still find them."""

    EXPECTED: ClassVar = {
        "R": [("R002", "Completed"), ("R004", "Completed"), ("R005", "Completed"),
              ("R006", "Renamed"), ("R009", "Updated"), ("R010", "Updated"),
              ("R011", "Updated"), ("R012", "Completed"), ("R013", "Completed"),
              ("R014", "Completed"), ("R015", "Created"), ("R016", "Created")],
        "Q": [("Q001", "No Change"), ("Q003", "Updated"), ("Q004", "Completed"),
              ("Q005", "Created"), ("Q006", "Created")],
        "P": [("P-APPL01", "Completed"), ("P-HVAC01", "Scheduling"), ("P-PLMB01", "In Progress")],
    }

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        shutil.copytree(Path(__file__).parent / "fixtures" / "data-v1", Path(self.tmp) / "data")
        self.store = Store(Path(self.tmp) / "data")
        # Only the old system's summaries matter here; drop reports issued since.
        for p in self.store.reports_dir.glob("*"):
            if p.stem > "2026-10-04":
                p.unlink()
        migrate(self.store)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_reproduces_2026_10_04(self):
        s = build_summary(self.store, date(2026, 10, 4))
        got = {p: [(r.item.id, r.evolution) for r in sec.rows] for p, sec in s.sections.items()}
        self.assertEqual(got, self.EXPECTED)
        self.assertIn("Bike rack", s.notes)

    def test_reproduces_every_old_summary(self):
        old = [r for r in self.store.reports() if r.issued]
        self.assertEqual(len(old), 8)
        current = {**{i.id: i.id for i in self.store.items()}, **self.store.former_ids()}
        for rec in old:
            with self.subTest(rec.date):
                s = build_summary(self.store, rec.date)
                self.assertEqual(sorted((r.item.id, r.evolution) for r in s.rows()),
                                 sorted((current[r["id"]], r["evolution"]) for r in rec.rows if r["id"] in current))
                self.assertEqual(s.notes, rec.notes)

    def test_completed_items_drop_off_next_report(self):
        s = build_summary(self.store, date(2026, 10, 18))
        listed = {r.item.id for r in s.rows()}
        for gone in ("R002", "R004", "R012", "R013", "R014", "Q004", "P-APPL01"):
            self.assertNotIn(gone, listed)
        self.assertIn("P-HVAC01", listed)
        self.assertEqual(next(r.evolution for r in s.rows() if r.item.id == "R005"), "Reopened")  # 10/09


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store = Store(self.tmp)
        self.store.init()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_next_id_skips_past_gaps(self):
        self.assertEqual(self.store.next_id("R"), "R001")
        self.store.save(Item(id="R007", title="x"))
        self.assertEqual(self.store.next_id("R"), "R008")

    def test_report_cadence(self):
        self.assertEqual(self.store.next_report_date(date(2026, 10, 9)), date(2026, 10, 18))
        self.assertEqual(self.store.next_report_date(date(2026, 10, 18)), date(2026, 10, 18))
        self.assertEqual(self.store.next_report_date(date(2026, 9, 30)), date(2026, 10, 4))

    def test_window_starts_at_previous_issued_report(self):
        self.store.save_report(ReportRecord(date(2026, 10, 4), issued="2026-10-04T00:00:00"))
        self.assertEqual(self.store.previous_issued(date(2026, 10, 18)), date(2026, 10, 4))
        self.assertIsNone(self.store.previous_issued(date(2026, 10, 4)))

    def test_round_trip(self):
        it = Item(id="P-HVAC01", title="Gutters", origin=date(2026, 1, 2), schedule=Seasonal(["Fa", "sp"]))
        it.add_log(date(2026, 1, 3), "Bought ladder")
        it.add_event(date(2026, 1, 4), "status", status="scheduling")
        self.store.save(it)
        back = self.store.get("p-hvac01")
        self.assertEqual(back.to_dict(), it.to_dict())
        self.assertEqual(back.last_cell, "Fa/Sp")


if __name__ == "__main__":
    unittest.main()
