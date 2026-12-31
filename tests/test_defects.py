"""Defects (D items): known problems kept on file, never on the biweekly
report, printed together by the Defects report."""

import contextlib
import io
import json
import shutil
import tempfile
import unittest
from datetime import date
from pathlib import Path

from housemaint import actions
from housemaint.check import run_checks
from housemaint.cli import main
from housemaint.engine import build_summary, defect_rows
from housemaint.export import item_status
from housemaint.model import Item
from housemaint.render import build_defects, compile_pdf
from housemaint.store import Store

try:
    from housemaint.web import create_app
except ImportError:  # Flask not installed
    create_app = None

D = date(2026, 10, 10)


class DefectTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.store = Store(self.tmp / "data")
        self.store.init()
        self.store.save(Item("R001", "Deck supports", origin=date(2026, 9, 1)))
        self.minor = actions.create_item(self.store, "defect", "Cracked basement slab", date(2026, 9, 1),
                                         severity="minor", source="Home inspection 05/2026", today=D)
        self.hazard = actions.create_item(self.store, "D", "Missing GFCI by sink", date(2026, 9, 2),
                                          severity="Hazard", today=D)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_created_with_the_next_d_id_and_its_fields(self):
        self.assertEqual((self.minor.id, self.hazard.id), ("D001", "D002"))
        stored = json.loads((self.store.items_dir / "D002.json").read_text())
        self.assertEqual((stored["severity"], stored["source"]), ("hazard", ""))
        self.assertEqual(stored["log"][0]["entry"], "Item created")
        self.assertNotIn("severity", json.loads((self.store.items_dir / "R001.json").read_text()))

    def test_severity_is_required_and_only_for_defects(self):
        with self.assertRaisesRegex(ValueError, "severity"):
            actions.create_item(self.store, "D", "No severity", D)
        with self.assertRaisesRegex(ValueError, "Only defects"):
            actions.create_item(self.store, "R", "Repair", D, severity="minor")
        with self.assertRaisesRegex(ValueError, "needs a severity"):
            Item.from_dict({"id": "D009", "title": "Hand-edited"})

    def test_never_on_the_biweekly_report(self):
        summary = build_summary(self.store, date(2026, 10, 18))
        self.assertNotIn("D", summary.sections)
        self.assertEqual([r.item.id for r in summary.rows()], ["R001"])
        self.assertEqual(summary.paused, [])

    def test_only_closed_and_reopened(self):
        for verb in ("defer", "cancel", "skip"):
            with self.assertRaisesRegex(ValueError, "only be closed or reopened"):
                actions.record_event(self.store, "D001", verb, D)
        with self.assertRaisesRegex(ValueError, "not a defect"):
            actions.record_event(self.store, "R001", "close", D)
        item = actions.record_event(self.store, "D001", "close", D, log="Sealed by the mason")
        self.assertEqual(item.history[-1].data["result"], "Sealed by the mason")
        self.assertEqual(item_status(item, D)["status"], "closed")
        actions.record_event(self.store, "D001", "reopen", D)
        self.assertEqual(item_status(self.store.get("D001"), D)["status"], "open")
        actions.record_event(self.store, "D001", "complete", D)  # also closes a defect
        self.assertEqual(item_status(self.store.get("D001"), D)["status"], "closed")

    def test_severity_and_source_changes_are_recorded(self):
        item, _ = actions.edit_item(self.store, "D001", {"severity": "major", "source": "Electrician"}, D)
        self.assertEqual((item.severity, item.source), ("major", "Electrician"))
        self.assertEqual([e.data["field"] for e in item.history if e.event == "updated"], ["severity", "source"])
        with self.assertRaisesRegex(ValueError, "Unknown severity"):
            actions.edit_item(self.store, "D001", {"severity": "awful"}, D)
        with self.assertRaisesRegex(ValueError, "not a defect"):
            actions.edit_item(self.store, "R001", {"severity": "minor"}, D)

    def test_report_rows_open_first_by_severity(self):
        actions.create_item(self.store, "D", "Loose handrail", date(2026, 9, 3), severity="hazard", today=D)
        actions.record_event(self.store, "D002", "close", D, log="Fixed under R001")
        self.assertEqual([r.item.id for r in defect_rows(self.store, D)], ["D003", "D001"])
        rows = defect_rows(self.store, D, include_closed=True)
        self.assertEqual([(r.item.id, r.evolution) for r in rows],
                         [("D003", "Open"), ("D001", "Open"), ("D002", "Closed")])

    def test_defects_report_printout(self):
        actions.record_event(self.store, "D001", "close", D, log="Patched")
        source = build_defects(self.store, D).source
        self.assertIn("Known Defects", source)
        self.assertIn("Missing GFCI by sink", source)
        self.assertNotIn("Cracked basement slab", source)
        source = build_defects(self.store, D, include_closed=True).source
        self.assertIn("Closed 10/10/26: Patched", source)
        self.assertIn("\\textbf{Severity:} Minor\\qquad \\textbf{Source:} Home inspection 05/2026", source)
        if shutil.which("pdflatex"):
            self.assertTrue(compile_pdf(source).startswith(b"%PDF"))

    def test_check_flags_pauses_on_a_defect(self):
        item = self.store.get("D001")
        item.add_event(D, "deferred")
        self.store.save(item)
        problems = [p for p in run_checks(self.store, today=D) if p.level == "error"]
        self.assertEqual([p.where for p in problems], ["items/D001.json"])
        self.assertIn("only closed", problems[0].message)

    def test_export_lists_severity_and_source(self):
        entry = item_status(self.store.get("D001"), D)
        self.assertEqual((entry["category"], entry["status"], entry["severity"], entry["source"]),
                         ("D", "open", "minor", "Home inspection 05/2026"))
        self.assertNotIn("severity", item_status(self.store.get("R001"), D))

    def test_command_line(self):
        def run(*args):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                code = main(["--data", str(self.store.root), *args])
            return code, out.getvalue()

        self.assertEqual(run("new", "D", "Sagging gutter", "--severity", "major", "--source", "Observed"),
                         (0, "Created D003: Sagging gutter\n"))
        self.assertEqual(run("new", "D", "No severity")[0], 1)
        out = run("list")[1]
        self.assertIn("Open defects", out)
        self.assertIn("D002      Missing GFCI by sink", out)
        self.assertEqual(run("defect", "D003", "--source", "")[1], "D003: Major\n")
        self.assertEqual(run("close", "D003", "--log", "Rehung")[0], 0)
        self.assertIn("Closed:", run("show", "D003")[1])
        tex = self.tmp / "defects.tex"
        self.assertEqual(run("defects", "--all", "--tex", "--out", str(tex))[0], 0)
        self.assertIn("Sagging gutter", tex.read_text())

    @unittest.skipIf(create_app is None, "Flask not installed")
    def test_web_page(self):
        app = create_app(self.store.root)
        client = app.test_client()
        r = client.post("/items/new", data={"category": "D", "title": "Rusty lintel", "severity": "major",
                                            "source": "Painter", "origin": "2026-10-01"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.store.get("D003").source, "Painter")
        page = client.get("/?item=D003").get_data(as_text=True)
        self.assertIn("Close defect", page)
        self.assertNotIn("Cancel item", page)
        client.post("/item/D003/edit", data={"severity": "hazard", "source": "Painter"})
        self.assertEqual(self.store.get("D003").severity, "hazard")
        self.assertIn("Defects", client.get("/items?cat=D").get_data(as_text=True))
        self.assertIn("Defects report", client.get("/reports").get_data(as_text=True))
        if shutil.which("pdflatex"):
            r = client.get("/defects?all=1")
            self.assertEqual((r.status_code, r.data[:4]), (200, b"%PDF"))


if __name__ == "__main__":
    unittest.main()
