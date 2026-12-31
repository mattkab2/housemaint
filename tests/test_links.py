"""Links between related items: kept on both items, through renumbering,
on the web page and on the printed sheet, without changing the report."""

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
from housemaint.engine import evaluate
from housemaint.model import Item
from housemaint.render import build_packet
from housemaint.schedule import Seasonal
from housemaint.store import Store

try:
    from housemaint.web import create_app
except ImportError:  # Flask not installed
    create_app = None

D = date(2026, 10, 10)


class LinkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.store = Store(self.tmp / "data")
        self.store.init()
        well = Item("R004", "Regrade Window Well", origin=date(2026, 5, 1))
        well.add_event(date(2026, 9, 1), "completed")
        self.store.save(well)
        self.store.save(Item("R006", "Kitchen Circuit Survey", origin=date(2026, 6, 1)))
        self.store.save(Item("P-EXTR01", "Window Caulk Check", origin=date(2026, 9, 1),
                             schedule=Seasonal(["spring"])))

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_a_link_is_kept_on_both_items(self):
        a, b = actions.link(self.store, "r004", "P-EXTR01", D, by="Sam")
        self.assertEqual((a.related, b.related), (["P-EXTR01"], ["R004"]))
        stored = json.loads((self.store.items_dir / "P-EXTR01.json").read_text())
        self.assertEqual(stored["related"], ["R004"])
        self.assertEqual(stored["history"][-1], {"date": "2026-10-10", "event": "linked", "item": "R004", "by": "Sam"})
        self.assertEqual([i.id for i in self.store.related(self.store.get("R004"))], ["P-EXTR01"])
        self.assertEqual(run_checks(self.store, today=D), [])

        with self.assertRaisesRegex(ValueError, "already linked"):
            actions.link(self.store, "P-EXTR01", "R004", D)
        with self.assertRaisesRegex(ValueError, "itself"):
            actions.link(self.store, "R006", "r006", D)
        self.assertEqual(self.store.get("R006").related, [])   # a refused link changes nothing

        actions.link(self.store, "P-EXTR01", "R004", D, remove=True)
        self.assertEqual((self.store.get("R004").related, self.store.get("P-EXTR01").related), ([], []))
        self.assertEqual(self.store.get("R004").history[-1].event, "unlinked")
        with self.assertRaisesRegex(ValueError, "isn't linked"):
            actions.link(self.store, "R004", "P-EXTR01", D, remove=True)

    def test_linking_does_not_change_the_report(self):
        before = evaluate(self.store.get("R006"), date(2026, 10, 4), date(2026, 10, 18))
        actions.link(self.store, "R006", "R004", D)
        after = evaluate(self.store.get("R006"), date(2026, 10, 4), date(2026, 10, 18))
        self.assertEqual((before.evolution, after.evolution), ("No Change", "No Change"))

    def test_links_follow_a_renumbered_task(self):
        actions.link(self.store, "R004", "P-EXTR01", D)
        task, _ = actions.edit_item(self.store, "P-EXTR01", {"type_code": "PLMB"}, D)
        self.assertEqual(task.id, "P-PLMB01")
        self.assertEqual(self.store.get("R004").related, ["P-PLMB01"])
        self.assertEqual(task.related, ["R004"])
        self.assertEqual(run_checks(self.store, today=D), [])

    def test_check_finds_broken_links(self):
        r6 = self.store.get("R006")
        r6.related = ["R004", "R099"]          # e.g. a hand edit: one-sided, and to nothing
        self.store.save(r6)
        found = {(p.level, p.message) for p in run_checks(self.store, today=D)}
        self.assertIn(("error", "linked to R099, which doesn't exist"), found)
        self.assertIn(("warning", 'linked to R004, but R004 doesn\'t link back; add "R006" to its "related"'), found)

    def test_sheet_lists_related_items(self):
        actions.link(self.store, "R006", "P-EXTR01", D)
        actions.link(self.store, "R006", "R004", D)           # listed in report order, not link order
        source = build_packet(self.store, date(2026, 10, 18), sheets="all").source
        self.assertIn(r"Related: \textbf{R004} Regrade Window Well; \textbf{P-EXTR01} Window Caulk Check}", source)

    def test_command_line(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(main(["--data", str(self.store.root), "link", "R004", "P-EXTR01", "--date", "10/10/2026"]), 0)
            main(["--data", str(self.store.root), "show", "R004"])
            self.assertEqual(main(["--data", str(self.store.root), "unlink", "P-EXTR01", "R004"]), 0)
        text = out.getvalue()
        self.assertIn("R004 and P-EXTR01 are linked", text)
        self.assertIn("Related: P-EXTR01  Window Caulk Check", text)
        self.assertIn("P-EXTR01 and R004 are no longer linked", text)


@unittest.skipIf(create_app is None, "Flask not installed")
class LinkPageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.store = Store(self.tmp / "data")
        self.store.init()
        self.store.save(Item("R004", "Regrade Window Well", origin=date(2026, 5, 1)))
        self.store.save(Item("R006", "Kitchen Circuit Survey", origin=date(2026, 6, 1)))
        self.client = create_app(self.store.root).test_client()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_link_unlink_and_new_linked_item(self):
        page = self.client.get("/?item=R004").get_data(as_text=True)
        self.assertIn('<option value="R006">R006 · Kitchen Circuit Survey</option>', page)
        self.assertIn("Link it to R004", page)                      # the New item dialog offers it

        r = self.client.post("/item/R004/link", data={"other": "R006", "next": "/items?item=R004"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.store.get("R006").related, ["R004"])
        page = self.client.get("/items?item=R004").get_data(as_text=True)
        self.assertIn('href="/items?item=R006"', page)               # opens the other item, same page
        self.assertNotIn('<option value="R006">', page)              # no longer offered
        self.assertIn("Linked to R006", self.client.get("/?item=R004&tab=history").get_data(as_text=True))

        self.client.post("/item/R004/link", data={"other": "R006", "remove": "1", "next": "/?item=R004"})
        self.assertEqual(self.store.get("R004").related, [])

        self.client.post("/items/new", data={"category": "P", "title": "Window Caulk Check", "type_code": "EXTR",
                                             "kind": "seasonal", "seasons": "spring", "origin": "2026-10-10",
                                             "link_to": "R004", "next": "/?item=R004"})
        self.assertEqual(self.store.get("R004").related, ["P-EXTR01"])
        r = self.client.post("/item/R004/link", data={"other": "", "next": "/?item=R004"})
        self.assertEqual(r.status_code, 302)                         # refused with a message, not an error page


if __name__ == "__main__":
    unittest.main()
