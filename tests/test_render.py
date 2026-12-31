import re
import shutil
import subprocess
import tempfile
import unittest
from datetime import date
from pathlib import Path

from housemaint import actions
from housemaint.latex import rich, tex
from housemaint.model import Item, procedure_blocks
from housemaint.render import build_packet, compile_pdf, render_pdf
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
        [block] = procedure_blocks("1. Turn off\n- Swap filter\n[ ] Date it\n\n  Turn on  ")
        self.assertEqual((block.heading, block.steps), ("", ["Turn off", "Swap filter", "Date it", "Turn on"]))
        self.assertEqual(procedure_blocks(" \n"), [])

    def test_procedure_blocks(self):
        blocks = procedure_blocks("Cool down\n## Filters\nSoak\nRinse\n##if needed: Bulb\nSwap it\n## Finish\n### Not a heading")
        self.assertEqual([(b.heading, b.optional, b.first, b.steps) for b in blocks],
                         [("", False, 1, ["Cool down"]), ("Filters", False, 2, ["Soak", "Rinse"]),
                          ("if needed: Bulb", True, 4, ["Swap it"]), ("Finish", False, 5, ["### Not a heading"])])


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
        it.procedure = "Step with & and %\n[Bracketed] step\n## If needed: 50% & up\nThird\n## Empty"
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

    def test_enclosures_are_printed_behind_the_sheet(self):
        it = Item(id="R001", title="Deck", origin=date(2026, 9, 1))
        src = self._enclosure_pdf()
        self.store.add_enclosure(it, src.name, src.read_bytes(), "Receipt", date(2026, 10, 10))
        it.add_event(date(2026, 10, 10), "updated", field="enclosures")  # as actions.enclose records
        self.store.add_enclosure(it, "old.pdf", src.read_bytes(), "Old permit", date(2026, 9, 2))  # before the window
        self.store.add_enclosure(it, "later.pdf", src.read_bytes(), "Later", date(2026, 10, 25))  # after the report
        self.store.save(it)
        d = date(2026, 10, 18)
        count = lambda mode: build_packet(self.store, d, enclosures=mode).source.count("\\includepdf")
        self.assertEqual([count(None), count("new"), count("all"), count("none")], [1, 1, 2, 0])
        self.store.set_config("enclosures", "all")
        self.assertEqual(count(None), 2)
        with self.assertRaises(ValueError):
            count("some")
        pdf, warnings = render_pdf(self.store, d, enclosures="new")
        self.assertEqual(warnings, [])
        without, _ = render_pdf(self.store, d, enclosures="none")
        if not shutil.which("pdfinfo"):
            self.skipTest("pdfinfo not installed; can't count pages")
        self.assertEqual(self._pages(pdf), self._pages(without) + 1)

    def test_only_the_chosen_pages_print(self):
        src = compile_pdf("\\documentclass{article}\\begin{document}" + "x\\newpage " * 5 + "\\end{document}")
        self.store.save(Item(id="R001", title="Deck", origin=date(2026, 9, 1)))
        d = date(2026, 10, 18)
        with self.assertRaisesRegex(ValueError, "manual.pdf has 5 pages, so it can't print 2-6"):
            actions.enclose(self.store, "R001", "manual.pdf", src, "", date(2026, 10, 10), pages="2-6")
        actions.enclose(self.store, "R001", "manual.pdf", src, "", date(2026, 10, 10), pages="1-2,5")
        packet = build_packet(self.store, d).source
        self.assertIn("\\includepdf[pages={1-2,5}]{enc-R001-1.pdf}", packet)
        self.assertIn("attached (pages 1-2,5)", packet)
        pdf, warnings = render_pdf(self.store, d)
        without, _ = render_pdf(self.store, d, enclosures="none")
        self.assertEqual(warnings, [])
        if shutil.which("pdfinfo"):
            self.assertEqual(self._pages(pdf), self._pages(without) + 3)
        with self.assertRaisesRegex(ValueError, "has 5 pages"):
            actions.correct(self.store, "R001", "enclosure", 1, pages="9")
        actions.correct(self.store, "R001", "enclosure", 1, pages="none")
        self.assertNotIn("\\includepdf", build_packet(self.store, d, enclosures="all").source)

    def _pages(self, pdf: bytes) -> int:
        path = self.tmp / "count.pdf"
        path.write_bytes(pdf)
        out = subprocess.run(["pdfinfo", str(path)], capture_output=True, text=True, check=True).stdout
        return int(re.search(r"^Pages:\s+(\d+)", out, re.MULTILINE).group(1))

    def test_old_enclosure_setting_still_counts(self):
        self.assertEqual(self.store.config()["enclosures"], "new")
        self.store.set_config("enclosures", None)              # a config.json from before 1.1.0
        self.store.set_config("print_new_enclosures", False)   # with the setting it replaced
        self.assertEqual(self.store.config()["enclosures"], "none")
        self.store.set_config("enclosures", "all")
        self.assertEqual(self.store.config()["enclosures"], "all")
        self.assertNotIn("print_new_enclosures", self.store.config())

    @unittest.skipUnless(shutil.which("lualatex") and shutil.which("kpsewhich") and subprocess.run(
        ["kpsewhich", "markdown.sty"], capture_output=True, check=False).stdout, "lualatex or the markdown package not installed")
    def test_markdown_enclosure_is_rendered_behind_the_sheet(self):
        it = Item(id="R001", title="Water heater", origin=date(2026, 9, 1))
        md = ("# Flush\n\nDrain **2 gallons**; 100% of the 1/2\" fittings & $5 parts_list.\n\n"
              "- [ ] Gas off\n- [x] Drain open\n\n| Part | Size |\n|---|---|\n| Anode | 3/4\" |\n\n"
              "![Valve](valve.png)\n")
        self.store.add_enclosure(it, "valve.png", self._enclosure_png(), "Valve", date(2026, 9, 2))
        self.store.add_enclosure(it, "flush.md", md.encode(), "Flush notes", date(2026, 10, 10))
        it.add_event(date(2026, 10, 10), "updated", field="enclosures")
        self.store.save(it)
        d = date(2026, 10, 18)
        self.assertIn("\\includepdf[pages=-]{enc-R001-2.pdf}", build_packet(self.store, d).source)
        pdf, warnings = render_pdf(self.store, d)
        self.assertEqual(warnings, [])
        without, _ = render_pdf(self.store, d, enclosures="none")
        if shutil.which("pdfinfo"):
            self.assertEqual(self._pages(pdf), self._pages(without) + 1)
        self.store.add_enclosure(it, "broken.md", b"![](missing.png)\n", "Broken", date(2026, 10, 11))
        self.store.save(it)
        pdf, warnings = render_pdf(self.store, d)     # a bad Markdown file drops the enclosures, with a warning
        self.assertTrue(pdf.startswith(b"%PDF"))
        self.assertIn("broken.md", warnings[0])

    def _enclosure_png(self) -> bytes:
        src = "\\documentclass{article}\\begin{document}Valve\\end{document}"
        path = self.tmp / "valve.pdf"
        path.write_bytes(compile_pdf(src))
        if not shutil.which("pdftoppm"):
            self.skipTest("pdftoppm not installed; can't make a test image")
        subprocess.run(["pdftoppm", "-png", "-r", "20", "-singlefile", str(path), str(self.tmp / "valve")], check=True)
        return (self.tmp / "valve.png").read_bytes()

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
