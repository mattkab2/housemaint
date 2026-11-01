"""Reports made late: a missed report date can still be previewed and issued,
showing the log as it stood on that date."""

import shutil
import tempfile
import unittest
from datetime import date
from pathlib import Path

from housemaint import actions
from housemaint.model import Item
from housemaint.render import build_packet
from housemaint.store import ReportRecord, Store

try:
    from housemaint.web import create_app
except ImportError:  # Flask not installed
    create_app = None


class BackdatedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.store = Store(self.tmp)
        self.store.init()                                       # cadence: 10/04, 10/18, 11/01, ...
        self.store.save_report(ReportRecord(date(2026, 10, 4), issued="2026-10-04T08:00:00"))
        it = Item("R001", "Deck supports", origin=date(2026, 9, 1))
        it.add_log(date(2026, 10, 10), "Posts inspected")
        it.add_log(date(2026, 10, 19), "Brackets ordered")      # after the missed 10/18 report
        it.comments = "Two posts loose"
        self.store.save(it)
        self.store.add_enclosure(it, "quote.pdf", b"%PDF-1.4", "Quote", date(2026, 10, 19))
        self.store.save(it)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_missed_dates_since_the_last_issued_report(self):
        self.assertEqual(self.store.missed_reports(date(2026, 10, 20)), [date(2026, 10, 18)])
        self.assertEqual(self.store.missed_reports(date(2026, 10, 18)), [])      # today's is upcoming
        self.assertEqual(self.store.missed_reports(date(2026, 11, 20)), [date(2026, 11, 15), date(2026, 11, 1),
                                                                         date(2026, 10, 18)])

    def test_late_report_shows_the_log_as_it_stood(self):
        source = build_packet(self.store, date(2026, 10, 18), sheets="all").source
        self.assertIn("Posts inspected", source)
        self.assertNotIn("Brackets ordered", source)             # written after the report date
        self.assertNotIn("quote.pdf", source)                     # attached after it too
        self.assertIn("Two posts loose", source)                  # text sections are as they are now
        self.assertIn("Brackets ordered", build_packet(self.store, date(2026, 11, 1), sheets="all").source)

    @unittest.skipUnless(create_app and shutil.which("pdflatex"), "needs Flask and pdflatex")
    def test_issue_a_missed_report_from_the_reports_page(self):
        today = date(2026, 10, 20)
        client = create_app(self.store.root).test_client()
        from unittest import mock
        with mock.patch("housemaint.web.date") as fake:
            fake.today.return_value, fake.fromisoformat = today, date.fromisoformat
            self.assertIn("The 10/18/2026 report was never issued", client.get("/").data.decode())
            page = client.get("/reports").data.decode()
            self.assertIn("Missed", page)
            self.assertIn('href="/reports/2026-10-18"', page)
            page = client.get("/reports/2026-10-18").data.decode()
            self.assertIn("This date has passed", page)
            with client.post("/reports/2026-10-18/issue", data={"sheets": "all"}) as r:
                self.assertEqual(r.status_code, 302)
            self.assertNotIn("Missed", client.get("/reports").data.decode())
        self.assertTrue(self.store.report(date(2026, 10, 18)).issued)
        self.assertEqual(self.store.previous_issued(date(2026, 11, 1)), date(2026, 10, 18))


if __name__ == "__main__":
    unittest.main()
