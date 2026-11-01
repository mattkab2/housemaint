import re
import shutil
import subprocess
import tempfile
import unittest
from datetime import date
from pathlib import Path

from housemaint.latex import rich, tex
from housemaint.model import Item
from housemaint.render import _procedure_steps, build_packet, compile_pdf, render_pdf
from housemaint.schedule import Interval, Seasonal
from housemaint.store import ReportRecord, Store


class EscapeTests(unittest.TestCase):
    def test_special_characters(self):
        self.assertEqual(tex("R&D 100% $5 #3 a_b"), r"R\&D 100\% \$5 \#3 a\_b")
        self.assertEqual(tex("<40%"), r"\textless{}40\%")

    def test_ordinals_get_superscripts(self):
        self.assertEqual(tex("2nd floor"), r"2\textsuperscript{nd} floor")
        self.assertEqual(tex("21st, 3rd and 4th"),
                         r"21\textsuperscript{st}, 3\textsuperscript{rd} and 4\textsuperscript{th}")
        self.assertEqual(tex("MERV11th"), "MERV11th")  # not a standalone ordinal

    def test_rich_text(self):
        out = rich("Line one\nLine two\n\n- bullet\n  - sub\n- back")
        self.assertIn("Line one\\\\\nLine two\\par", out)
        self.assertEqual(out.count("\\begin{itemize}"), 2)
        self.assertEqual(out.count("\\end{itemize}"), 2)
        self.assertEqual(rich("  \n"), "")

    def test_procedure_steps(self):
        steps = _procedure_steps("1. Turn off\n- Swap filter\n[ ] Date it\n\n  Turn on  ")
        self.assertEqual(steps, ["Turn off", "Swap filter", "Date it", "Turn on"])


@unittest.skipUnless(shutil.which("pdflatex"), "pdflatex not installed")
class CompileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.store = Store(self.tmp / "data")
        self.store.init()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_awkward_text_compiles(self):
        it = Item(id="R001", title="Fix {braces} & 50% of $cost #1 ~ ^ \\ | <>",
                  origin=date(2026, 10, 10))
        it.add_log(date(2026, 10, 11), "½ inch tube, 2nd floor, café, 45° elbow")
        it.comments = "- one\n  - two\n    - three\n\nPara"
        it.procedure = "Step with & and %\nSecond step"
        it.reference = "- Part #12_34"
        self.store.save(it)
        self.store.save(Item(id="P-HVAC01", title="Overdue thing", origin=date(2026, 6, 1),
                             schedule=Seasonal(["Su"])))
        self.store.save(Item(id="P-HVAC02", title="Filter", origin=date(2026, 6, 1),
                             schedule=Interval(90, "days")))
        self.store.save_report(ReportRecord(date(2026, 10, 18), notes="- note & more"))
        pdf, warnings = render_pdf(self.store, date(2026, 10, 18))
        self.assertTrue(pdf.startswith(b"%PDF"))
        self.assertEqual(warnings, [])

    def _enclosure_pdf(self) -> Path:
        src = "\\documentclass{article}\\begin{document}Receipt\\end{document}"
        path = self.tmp / "receipt.pdf"
        path.write_bytes(compile_pdf(src))
        return path

    def test_new_enclosures_are_printed_behind_the_sheet(self):
        it = Item(id="R001", title="Deck", origin=date(2026, 9, 1))
        src = self._enclosure_pdf()
        self.store.add_enclosure(it, src.name, src.read_bytes(), "Receipt", date(2026, 10, 10))
        it.add_event(date(2026, 10, 10), "updated", field="enclosures")  # as actions.enclose records
        old = self.tmp / "old.pdf"
        shutil.copy(self._enclosure_pdf(), old)
        self.store.add_enclosure(it, old.name, old.read_bytes(), "Old permit", date(2026, 9, 2))  # before the window
        self.store.save(it)
        source = build_packet(self.store, date(2026, 10, 18)).source
        self.assertEqual(source.count("\\includepdf"), 1)
        pdf, warnings = render_pdf(self.store, date(2026, 10, 18))
        self.assertEqual(warnings, [])
        without, _ = render_pdf(self.store, date(2026, 10, 18), enclosures=False)
        if not shutil.which("pdfinfo"):
            self.skipTest("pdfinfo not installed; can't count pages")
        self.assertEqual(self._pages(pdf), self._pages(without) + 1)

    def _pages(self, pdf: bytes) -> int:
        path = self.tmp / "count.pdf"
        path.write_bytes(pdf)
        out = subprocess.run(["pdfinfo", str(path)], capture_output=True, text=True).stdout
        return int(re.search(r"^Pages:\s+(\d+)", out, re.M).group(1))

    def test_broken_enclosure_falls_back_with_warning(self):
        bad = self.tmp / "broken.pdf"
        bad.write_bytes(b"not really a pdf")
        it = Item(id="R001", title="Deck", origin=date(2026, 9, 1))
        self.store.add_enclosure(it, bad.name, bad.read_bytes(), "Broken", date(2026, 10, 10))
        it.add_event(date(2026, 10, 10), "updated", field="enclosures")  # as actions.enclose records
        self.store.save(it)
        pdf, warnings = render_pdf(self.store, date(2026, 10, 18))
        self.assertTrue(pdf.startswith(b"%PDF"))
        self.assertEqual(len(warnings), 1)
        self.assertIn("broken.pdf", warnings[0])


if __name__ == "__main__":
    unittest.main()
