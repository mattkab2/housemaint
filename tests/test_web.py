"""The web page, through Flask's test client."""

import io
import shutil
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

try:
    from housemaint.web import create_app
except ImportError:  # Flask not installed
    create_app = None

from housemaint.check import run_checks
from housemaint.model import Item
from housemaint.schedule import Interval, Seasonal
from housemaint.store import ReportRecord, Store

TODAY = date.today()


@unittest.skipIf(create_app is None, "Flask not installed")
class WebTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.store = Store(self.tmp / "data")
        self.store.init()
        self.store.save(Item(id="R001", title="Deck supports", origin=TODAY - timedelta(days=30)))
        filt = Item(id="P-HVAC01", title="Furnace filter", origin=TODAY - timedelta(days=200), schedule=Interval(90, "days"))
        filt.add_event(TODAY - timedelta(days=80), "completed")
        self.store.save(filt)
        self.store.save(Item(id="P-HVAC02", title="Gutters", origin=TODAY - timedelta(days=10),
                             schedule=Seasonal(["fall", "spring"])))
        self.client = create_app(self.store.root).test_client()
        self.headers = {"X-Remote-User-Display-Name": "Sam Lee"}

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def post(self, url, data, **kw):
        return self.client.post(url, data=data, headers=self.headers, **kw)

    def test_every_page_renders(self):
        for url in ("/", "/?item=R001", "/?item=P-HVAC01&tab=notes", "/?item=P-HVAC01&tab=files",
                    "/?item=P-HVAC01&tab=procedure&edit=P-HVAC01", "/items?edit=R001",
                    "/?item=P-HVAC01&tab=history", "/items", "/items?q=deck&cat=R&state=open",
                    "/schedules", "/schedules?edit=P-HVAC01", "/reports"):
            r = self.client.get(url, headers=self.headers)
            self.assertEqual(r.status_code, 200, url)
        self.assertIn(b"SL", self.client.get("/", headers=self.headers).data)  # initials

    def test_ingress_prefix_in_links(self):
        r = self.client.get("/", headers={"X-Ingress-Path": "/api/hassio_ingress/abc123"})
        self.assertIn(b'href="/api/hassio_ingress/abc123/schedules"', r.data)
        self.assertIn(b"/api/hassio_ingress/abc123/static/app.css", r.data)

    def test_saving_under_ingress_stays_inside_the_add_on(self):
        # The page's forms send the path they came from; redirecting to it bare
        # ("/?item=R001") would leave the add-on and load Home Assistant inside itself.
        prefix = {"X-Ingress-Path": "/api/hassio_ingress/abc123"}
        page = self.client.get("/?item=R001", headers=prefix).data.decode()
        self.assertIn('name="next" value="/?item=R001"', page)
        for url, form in (("/item/R001/log", {"text": "Checked posts"}),
                          ("/item/R001/edit", {"comments": "Rot at post 3"}),
                          ("/item/R001/event", {"verb": "complete"}),
                          ("/item/R001/log", {"text": ""})):                 # an error goes back too
            with self.client.post(url, data={**form, "next": "/?item=R001"}, headers=prefix) as r:
                self.assertEqual(r.status_code, 302, url)
                self.assertTrue(r.headers["Location"].startswith("/api/hassio_ingress/abc123/"), r.headers["Location"])
        with self.client.post("/item/R001/log", data={"text": "x", "next": "https://example.com/"}, headers=prefix) as r:
            self.assertNotIn("example.com", r.headers["Location"])           # only paths inside the app

    def test_cross_site_posts_refused(self):
        r = self.client.post("/item/R001/log", data={"text": "x"}, headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(r.status_code, 403)

    def test_new_items(self):
        r = self.post("/items/new", {"category": "R", "title": "Loose downspout", "origin": TODAY.isoformat(),
                                     "next": "/"})
        self.assertEqual(r.headers["Location"], "/?item=R002")
        r = self.post("/items/new", {"category": "P", "type_code": "APPL", "title": "Dishwasher filter", "kind": "interval",
                                     "every": "6", "unit": "weeks", "notice": "7",
                                     "last_done": (TODAY - timedelta(days=3)).isoformat(),
                                     "first_log": "Rinsed it", "another": "1", "next": "/schedules"})
        self.assertEqual(r.headers["Location"], "/schedules?new=P")
        it = self.store.get("P-APPL01")                       # numbered within its type
        self.assertEqual((it.schedule.code, it.schedule.notice, it.log[0].by), ("Every 6w", 7, "Sam Lee"))
        r = self.post("/items/new", {"category": "P", "type_code": "HVAC", "title": "No seasons", "kind": "seasonal",
                                     "next": "/"})
        self.assertEqual(r.status_code, 302)  # error shown on the page it came from
        self.assertEqual(len([i for i in self.store.items() if i.title == "No seasons"]), 0)

    def test_as_needed_task(self):
        r = self.post("/items/new", {"category": "P", "type_code": "HVAC", "title": "Touch-up painting",
                                     "kind": "as_needed", "notice": "14", "next": "/"})  # notice is hidden and ignored
        self.assertEqual(r.headers["Location"], "/?item=P-HVAC03")
        self.assertEqual(self.store.get("P-HVAC03").schedule.to_dict(), {"type": "as_needed"})
        page = self.client.get("/?item=P-HVAC03", headers=self.headers).data.decode()
        self.assertIn('value="in_progress">Start</button>', page)
        self.assertIn("None until it's needed", self.client.get("/schedules", headers=self.headers).data.decode())
        self.post("/item/P-HVAC03/status", {"status": "in_progress", "next": "/?item=P-HVAC03"})
        page = self.client.get("/?item=P-HVAC03", headers=self.headers).data.decode()
        self.assertIn(f"Needed {TODAY:%m/%d/%Y}, in progress", page)

    def test_type_is_required_and_can_change(self):
        r = self.post("/items/new", {"category": "P", "title": "No type", "kind": "seasonal", "seasons": "fall",
                                     "next": "/"})
        self.assertEqual(r.status_code, 302)
        self.assertFalse([i for i in self.store.items() if i.title == "No type"])
        self.post("/item/P-HVAC02/edit", {"type_code": "EXTR", "kind": "seasonal", "seasons": ["fall", "spring"],
                                              "notice": "0", "effective": TODAY.isoformat()})
        it = self.store.get("P-HVAC02")                           # found under its old ID
        self.assertEqual(it.id, "P-EXTR01")
        self.assertIn(b"Renumbered (was P-HVAC02)", self.client.get("/?item=P-EXTR01&tab=history",
                                                                    headers=self.headers).data)
        self.assertEqual(self.client.get("/item/P-HVAC02").status_code, 302)  # old QR codes still land

    def test_log_event_and_correction(self):
        self.post("/item/R001/log", {"text": "Found rot at post 3", "date": TODAY.isoformat(), "next": "/?item=R001"})
        self.post("/item/R001/event", {"verb": "delay", "until": (TODAY + timedelta(days=30)).isoformat(),
                                       "date": TODAY.isoformat(), "log": "Wait for dry weather", "next": "/"})
        it = self.store.get("R001")
        self.assertEqual([e.event for e in it.history], ["delayed"])
        self.assertEqual(it.history[0].data["by"], "Sam Lee")
        self.post("/item/R001/correct", {"what": "log", "n": "1", "text": "Found rot at posts 3 and 4", "next": "/"})
        self.assertEqual(self.store.get("R001").sorted_log()[0].entry, "Found rot at posts 3 and 4")
        r = self.post("/item/R001/event", {"verb": "explode", "next": "/"})
        self.assertEqual(r.status_code, 400)

    def test_schedule_editor_records_a_dated_change(self):
        self.post("/item/P-HVAC01/edit", {"kind": "interval", "every": "60", "unit": "days", "notice": "14",
                                          "effective": (TODAY - timedelta(days=2)).isoformat(), "procedure": "Swap filter\nDate it",
                                          "reference": "16x25x1"})
        it = self.store.get("P-HVAC01")
        self.assertEqual((it.schedule.every, it.schedule.notice, it.procedure), (60, 14, "Swap filter\nDate it"))
        self.assertEqual([e.event for e in it.history], ["completed", "rescheduled", "updated", "updated"])
        self.assertEqual([e.date for e in it.history[1:]], [TODAY - timedelta(days=2), TODAY, TODAY])
        page = self.client.get("/schedules").data.decode()
        self.assertIn("Every 60 days", page)
        self.assertIn("Overdue since", page)  # 80 days since last done > 60

    def test_one_save_for_the_notes(self):
        self.post("/item/R001/edit", {"comments": "Rot", "reference": "4x4"})
        self.post("/item/R001/edit", {"comments": "Rot", "next_steps": "Buy post"})  # reference not sent: kept
        it = self.store.get("R001")
        self.assertEqual((it.comments, it.next_steps, it.reference), ("Rot", "Buy post", "4x4"))
        self.assertEqual([e.data["field"] for e in it.history], ["comments", "reference", "next_steps"])
        r = self.post("/item/R001/edit", {"next": "/?item=R001", "panel": "1", "tab": "notes"})
        self.assertEqual(r.headers["Location"], "/?item=R001&tab=notes")

    def test_editor_returns_to_the_page_it_was_opened_from(self):
        for sent, back in (({"next": "/schedules?edit=P-HVAC02"}, "/schedules"),
                           ({"next": "/items?q=gut&item=P-HVAC02&edit=P-HVAC02", "panel": "1", "tab": "files"},
                            "/items?q=gut&item=P-EXTR01&tab=files")):
            r = self.post("/item/P-HVAC02/edit", {"title": "Gutters", "type_code": "EXTR", **sent})
            self.assertEqual(r.headers["Location"], back)
        page = self.client.get("/?item=R001&edit=R001").data.decode()
        self.assertIn('href="/?item=R001&amp;tab=files"', page)      # links don't open the editor again

    def test_editor_errors_leave_the_page_open(self):
        script = {**self.headers, "X-From-Script": "1"}
        r = self.client.post("/item/P-HVAC02/edit", data={"title": "New", "kind": "seasonal"}, headers=script)
        self.assertEqual((r.status_code, self.store.get("P-HVAC02").title), (400, "Gutters"))
        self.assertIn("season", r.data.decode())
        r = self.client.post("/item/P-HVAC02/edit", data={"title": "New", "next": "/schedules"},
                             headers={**script, "X-Ingress-Path": "/api/x"})
        self.assertEqual((r.status_code, r.data), (200, b"/api/x/schedules"))
        self.assertIn(b"P-HVAC02: saved", self.client.get("/schedules").data)

    def test_procedure_tab(self):
        self.post("/item/R001/edit", {"procedure": "Cool <down>\n## If needed: Bulb\nSwap it",
                                      "reference": "See https://example.com/a?b=1 <now>"})
        page = self.client.get("/?item=R001&tab=procedure").data.decode()
        self.assertIn("<li>Cool &lt;down&gt;</li>", page)
        self.assertIn('<ol start="2"><li>Swap it</li>', page)
        self.assertIn('href="https://example.com/a?b=1"', page)
        self.assertIn("&lt;now&gt;", page)

    def test_refused_upload_keeps_the_others(self):
        files = [(io.BytesIO(b"%PDF-1.4 /Encrypt"), "locked.pdf"), (io.BytesIO(b"%PDF-1.4"), "ok.pdf")]
        r = self.post("/item/R001/files", {"file": files, "pages": "none", "next": "/?item=R001"},
                      content_type="multipart/form-data")
        self.assertEqual([(e.file, e.pages) for e in self.store.get("R001").enclosures], [("R001/ok.pdf", "none")])
        page = self.client.get(r.headers["Location"]).data.decode()
        self.assertIn("locked.pdf is password-protected or encrypted", page)
        self.assertIn("not printed", page)
        self.post("/item/R001/correct", {"what": "enclosure", "n": "1", "title": "ok", "pages": ""})  # blank: all
        self.assertEqual(self.store.get("R001").enclosures[0].pages, "")

    def test_upload_and_download(self):
        r = self.post("/item/R001/files", {"file": (io.BytesIO(b"%PDF-1.4\n"), "permit.pdf"), "title": "Permit",
                                           "next": "/?item=R001"}, content_type="multipart/form-data")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.store.get("R001").enclosures[0].title, "Permit")
        with self.client.get("/item/R001/files/1") as r:
            self.assertEqual(r.data, b"%PDF-1.4\n")
        self.post("/item/R001/files", {"file": (io.BytesIO("# Caf\u00e9".encode("latin-1")), "notes.md"),
                                       "next": "/?item=R001"}, content_type="multipart/form-data")
        with self.client.get("/item/R001/files/2") as r:                   # opens in the browser
            self.assertEqual(r.mimetype, "text/plain")
        self.assertIn("enclosure 2 (R001/notes.md) is not UTF-8 text and may not print correctly",
                      [p.message for p in run_checks(self.store, today=TODAY)])

    @unittest.skipUnless(shutil.which("pdflatex"), "pdflatex not installed")
    def test_notes_preview_and_issue(self):
        d = self.store.next_report_date(TODAY).isoformat()
        self.post(f"/reports/{d}/notes", {"notes": "- New filters\r\n  - Box of 6"})
        self.assertEqual(self.store.report(date.fromisoformat(d)).notes, "- New filters\n  - Box of 6")
        self.store.set_config("enclosures", "all")
        page = self.client.get(f"/reports/{d}").data
        self.assertIn(b'<option value="all" selected>All enclosures', page)  # defaults from settings
        self.assertIn(b'<option value="changed" selected>', page)
        with self.client.get(f"/reports/{d}/pdf?sheets=all&enclosures=none") as r:
            self.assertTrue(r.data.startswith(b"%PDF"))
        with self.client.get(f"/reports/{d}/pdf?enclosures=some") as r:  # refused, back to the page
            self.assertEqual(r.status_code, 302)
        self.post(f"/reports/{d}/issue", {"sheets": "none", "enclosures": "none"})
        rec = self.store.report(date.fromisoformat(d))
        self.assertTrue(rec.issued and (self.store.reports_dir / rec.pdf).exists())
        self.assertIn(b"Open PDF", self.client.get(f"/reports/{d}").data)
        self.assertEqual(rec.rows[0]["last"], (TODAY - timedelta(days=30)).strftime("%m/%d/%y"))

    def test_old_report_shows_its_printed_rows(self):
        self.store.save_report(ReportRecord(date(2026, 9, 6), "- Sheet not yet printed\n  - soon", "2026-09-06T00:00:00",
                                            rows=[{"id": "R001", "title": "Deck", "evolution": "No Change",
                                                   "last": "04/17/26", "overdue": False},
                                                  {"id": "P-HVAC09", "title": "Painting", "evolution": "Added Info",
                                                   "last": "As Needed", "overdue": False}]))
        page = self.client.get("/reports/2026-09-06").data.decode()
        self.assertIn("Added Info", page)
        self.assertIn('href="/?item=R001"', page)          # items that exist are linked
        self.assertNotIn("item=P-HVAC09", page)                # ones that don't aren't
        self.assertIn('<li class="depth-1">soon</li>', page)


if __name__ == "__main__":
    unittest.main()
