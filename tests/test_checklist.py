"""The seasonal checklist: which rounds it lists, and the printout."""

import shutil
import tempfile
import unittest
from datetime import date
from pathlib import Path

from housemaint.engine import season_checklist
from housemaint.model import Item
from housemaint.render import build_checklist, compile_pdf
from housemaint.schedule import Annual, AsNeeded, Interval, Seasonal
from housemaint.store import Store

TODAY = date(2026, 10, 11)  # in Fall 2026 (09/21-12/20)

try:
    from housemaint.web import create_app
except ImportError:  # Flask not installed
    create_app = None


class ChecklistTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.store = Store(self.tmp)
        self.store.init()
        filt = Item("P-HVAC02", "Furnace filter", origin=date(2026, 9, 1), schedule=Interval(30, "days"))
        filt.add_event(date(2026, 10, 5), "completed")                  # due 11/04, then 12/04
        gutters = Item("P-EXTR01", "Gutters", origin=date(2026, 1, 1), schedule=Seasonal(["fall", "spring"]))
        heater = Item("P-PLMB02", "Water heater flush", origin=date(2026, 1, 1), schedule=Annual(11, 1))
        late = Item("P-SAFE01", "Smoke detectors", origin=date(2026, 1, 1), schedule=Annual(9, 1))  # overdue
        paused = Item("P-YARD01", "Aerate lawn", origin=date(2026, 1, 1), schedule=Seasonal(["fall"]))
        paused.add_event(date(2026, 10, 1), "deferred")
        for it in (filt, gutters, heater, late, paused,
                   Item("P-INTR01", "Touch-up paint", origin=date(2026, 1, 1), schedule=AsNeeded()),
                   Item("R001", "Deck supports", origin=date(2026, 10, 1))):
            self.store.save(it)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_lists_every_scheduled_round_due_in_the_season(self):
        occ, rows = season_checklist(self.store, "Fa", TODAY)
        self.assertEqual(occ.label, "Fall 2026")                         # the one we're in
        self.assertEqual([(r.item.id, r.evolution) for r in rows],
                         [("P-PLMB02", "Due 11/01"), ("P-HVAC02", "Due 11/04"), ("P-HVAC02", "Due 12/04"),
                          ("P-EXTR01", "By 12/20")])                    # no as-needed, deferred, overdue or R/Q

    def test_next_occurrence_of_another_season(self):
        occ, rows = season_checklist(self.store, "spring", TODAY)
        self.assertEqual(occ.label, "Spring 2027")
        self.assertIn(("P-EXTR01", "By 06/20"), [(r.item.id, r.evolution) for r in rows])
        self.assertIn(("P-HVAC02", "Due 04/03"), [(r.item.id, r.evolution) for r in rows])  # projected on

    def test_printout_has_a_sheet_per_listed_round(self):
        source = build_checklist(self.store, "fall", TODAY).source
        self.assertIn("Seasonal Maintenance Checklist", source)
        self.assertEqual(source.count("\\titlebar{Maintenance Tracking Form}"), 4)
        self.assertIn("sheetend:P-HVAC02:2", source)                     # the second filter sheet
        self.assertIn("sheetend:P-HVAC02:3", source)
        self.assertIn("Fall 2026 checklist", source)
        if shutil.which("pdflatex"):
            self.assertTrue(compile_pdf(source).startswith(b"%PDF"))
            empty = build_checklist(self.store, "winter", date(2027, 6, 1)).source  # nothing then? still prints
            self.assertTrue(compile_pdf(empty).startswith(b"%PDF"))

    @unittest.skipUnless(create_app and shutil.which("pdflatex"), "needs Flask and pdflatex")
    def test_reports_page_offers_it(self):
        client = create_app(self.store.root).test_client()
        page = client.get("/reports").data.decode()
        self.assertIn("Seasonal checklist", page)
        with client.get("/checklist?season=winter") as r:
            self.assertEqual((r.status_code, r.mimetype), (200, "application/pdf"))
            self.assertTrue(r.data.startswith(b"%PDF"))
        with client.get("/checklist?season=monsoon") as r:
            self.assertEqual(r.status_code, 400)


if __name__ == "__main__":
    unittest.main()
