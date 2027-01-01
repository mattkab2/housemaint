"""Consumables with their own seasons: which parts each round lists, what a
completion, a skip, a reopen and a replacement between rounds do to them, and
how they reach Home Assistant, the export, the command line and the web page."""

import json
import shutil
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from housemaint import actions, export, ha
from housemaint.cli import main
from housemaint.engine import due_parts, evaluate, part_due, replay
from housemaint.model import Item
from housemaint.schedule import Annual, AsNeeded, Interval, Seasonal
from housemaint.store import Store

D = date
PARTS = "Main filter: 20x25x4 @ Spring, Fall\nWater panel: #12 @ Fall\nAux filter: 16x20x1 @ Spring"


def filters() -> Item:
    """Spring and fall filters: done once at the start (Spring 2026), parts set later."""
    it = Item("P-HVAC01", "HVAC filters", origin=D(2026, 5, 1), schedule=Seasonal(["spring", "fall"]))
    it.add_event(D(2026, 5, 21), "completed")
    it.set_consumables(PARTS, D(2026, 10, 1))
    return it


def names(parts: list[dict]) -> list[str]:
    return [c["name"] for c in parts]


def complete(it: Item, when: date, parts: dict[str, str]) -> None:
    it.add_event(when, "completed", parts=parts)


class ModelTests(unittest.TestCase):
    def test_seasons_are_parsed_and_written_back(self):
        it = filters()
        self.assertEqual(it.consumables[1], {"name": "Water panel", "part": "#12", "seasons": ["fall"]})
        self.assertEqual(it.consumables_text, PARTS)
        self.assertTrue(it.by_part)
        self.assertEqual(Item.from_dict(it.to_dict()).consumables, it.consumables)

    def test_seasons_must_be_the_tasks(self):
        it = filters()
        with self.assertRaisesRegex(ValueError, "Summer"):
            it.set_consumables("Pad @ Summer", D(2026, 10, 2))
        self.assertEqual(it.consumables_text, PARTS)                 # unchanged
        with self.assertRaisesRegex(ValueError, "seasonal"):
            it.reschedule(Interval(90, "days"), D(2026, 10, 2))
        other = Item("P-HVAC02", "Pad", origin=D(2026, 1, 1), schedule=Interval(90, "days"))
        with self.assertRaisesRegex(ValueError, "seasonal"):
            other.set_consumables("Pad @ Fall", D(2026, 10, 2))
        with self.assertRaisesRegex(ValueError, "different name"):
            other.set_consumables("Pad\nPad: x", D(2026, 10, 2))


class ReplayTests(unittest.TestCase):
    def test_rounds_list_their_parts(self):
        it = filters()
        s = replay(it, D(2026, 10, 15))
        self.assertEqual(s.round.label, "Fall 2026")
        # The aux filter was done in Spring 2026; the water panel never was.
        self.assertEqual(names(due_parts(it, s, s.round)), ["Main filter", "Water panel"])
        # Fall 2026: main and panel on their days, aux early.
        complete(it, D(2026, 11, 7), {"Main filter": "2026-11-07", "Water panel": "2026-10-17",
                                      "Aux filter": "2026-11-07"})
        s = replay(it, D(2027, 1, 1))
        self.assertEqual({n: (p.last, part_due(it, s, c).label) for c in it.consumables
                          for n, p in [(c["name"], s.parts[c["name"]])]},
                         {"Main filter": (D(2026, 11, 7), "Spring 2027"),
                          "Water panel": (D(2026, 10, 17), "Fall 2027"),
                          "Aux filter": (D(2026, 11, 7), "Spring 2027")})
        self.assertEqual(names(due_parts(it, s, s.round)), ["Main filter", "Aux filter"])
        # Spring 2027: the aux filter skipped waits for Spring 2028.
        complete(it, D(2027, 4, 1), {"Main filter": "2027-04-01", "Aux filter": "skipped"})
        s = replay(it, D(2027, 5, 1))
        self.assertEqual((s.parts["Aux filter"].last, part_due(it, s, it.consumables[2]).label),
                         (D(2026, 11, 7), "Spring 2028"))
        self.assertEqual(names(due_parts(it, s, s.round)), ["Main filter", "Water panel"])

    def test_a_round_completed_without_parts_replaces_its_due_parts(self):
        it = filters()
        it.add_event(D(2026, 11, 7), "completed")
        s = replay(it, D(2026, 12, 1))
        self.assertEqual({n: p.last for n, p in s.parts.items()},
                         {"Main filter": D(2026, 11, 7), "Water panel": D(2026, 11, 7),
                          "Aux filter": D(2026, 5, 21)})

    def test_skipped_round_and_reopen(self):
        it = filters()
        it.add_event(D(2026, 11, 7), "skipped")
        s = replay(it, D(2026, 12, 1))
        self.assertEqual(part_due(it, s, it.consumables[1]).label, "Fall 2027")   # panel waits a year
        self.assertIsNone(s.parts["Water panel"].last)
        it.add_event(D(2026, 12, 2), "reopened")
        s = replay(it, D(2026, 12, 3))
        self.assertEqual(part_due(it, s, it.consumables[1]).label, "Fall 2026")

    def test_replacement_between_rounds(self):
        it = filters()
        complete(it, D(2026, 11, 7), {"Main filter": "2026-11-07", "Water panel": "2026-11-07"})
        it.add_event(D(2027, 1, 10), "replaced", parts=["Main filter"])        # clogged early
        s = replay(it, D(2027, 2, 1))
        self.assertEqual((s.parts["Main filter"].last, part_due(it, s, it.consumables[0]).label),
                         (D(2027, 1, 10), "Spring 2027"))
        self.assertIn("Main filter", names(due_parts(it, s, s.round)))

    def test_sheet_and_checklist_rows_carry_the_parts(self):
        it = filters()
        row = evaluate(it, D(2026, 10, 4), D(2026, 10, 18))
        self.assertEqual(names(row.parts), ["Main filter", "Water panel"])
        complete(it, D(2026, 10, 20), {"Main filter": "2026-10-20", "Water panel": "2026-10-20"})
        row = evaluate(it, D(2026, 10, 18), D(2026, 11, 1))                 # the Completed row
        self.assertEqual((row.evolution, names(row.parts)), ("Completed", ["Main filter", "Water panel"]))


class IfNeededTests(unittest.TestCase):
    """A range hood cleaned every two months: a filter each time, a bulb if needed."""

    def hood(self, text="Filter: A1\nBulb: G9 @ If needed", schedule=None) -> Item:
        it = Item("P-APPL01", "Range hood", origin=D(2026, 1, 1), schedule=schedule or Interval(2, "months"))
        it.set_consumables(text, D(2026, 1, 1))
        return it

    def test_parsed_and_stored(self):
        it = self.hood()
        self.assertEqual(it.consumables[1], {"name": "Bulb", "part": "G9", "if_needed": True})
        self.assertEqual(it.consumables_text, "Filter: A1\nBulb: G9 @ if needed")
        self.assertEqual(Item.from_dict(it.to_dict()).consumables, it.consumables)

    def test_doing_the_task_does_not_replace_it(self):
        for schedule in (Interval(2, "months"), Seasonal(["fall", "spring"]), Annual(4, 1), AsNeeded()):
            with self.subTest(schedule.kind):
                it = self.hood(schedule=schedule)
                it.add_event(D(2026, 4, 1), "completed")
                complete(it, D(2026, 10, 1), {"Filter": "2026-10-01"})
                s = replay(it, D(2026, 10, 2))
                self.assertEqual({n: p.last for n, p in s.parts.items() if p.last}, {"Filter": D(2026, 10, 1)})
                self.assertNotIn("Bulb", names(due_parts(it, s, s.round)))
                it.add_event(D(2026, 10, 3), "replaced", parts=["Bulb"])
                self.assertEqual(replay(it, D(2026, 10, 4)).parts["Bulb"].last, D(2026, 10, 3))

    def test_home_assistant_and_export(self):
        it = self.hood()
        complete(it, D(2026, 3, 1), {"Filter": "2026-03-01", "Bulb": "2026-03-01"})
        complete(it, D(2026, 5, 1), {"Filter": "2026-05-01"})
        doc = ha.status(it, D(2026, 6, 1))
        filt, bulb = doc["parts"]
        self.assertEqual((filt["last_replaced"], filt["next_due"], filt["percent_remaining"]),
                         ("2026-05-01", doc["next_due"], doc["percent_remaining"]))
        self.assertEqual((bulb["last_replaced"], bulb["next_due"], bulb["percent_remaining"], bulb["due"]),
                         ("2026-03-01", None, None, False))
        self.assertEqual([t.split("/")[-2] for t, payload in ha.discovery(ha.entity_docs(doc)[2]) if payload],
                         ["last_replaced"])
        self.assertEqual([(p["last_replaced"], p["next_due"]) for p in export.item_status(it, D(2026, 6, 1))["parts"]],
                         [("2026-05-01", "2026-07-01"), ("2026-03-01", None)])

    def test_a_task_with_nothing_else_has_no_life(self):
        it = self.hood("Bulb @ if needed\nLamp cover @ if needed")
        self.assertIsNone(ha.status(it, D(2026, 6, 1))["last_replaced"])
        complete(it, D(2026, 3, 1), {"Bulb": "2026-03-01"})
        complete(it, D(2026, 5, 1), {})
        doc = ha.status(it, D(2026, 9, 1))                          # the cleaning itself is overdue
        self.assertEqual((doc["last_replaced"], doc["percent_remaining"], doc["next_due"], doc["due"]),
                         ("2026-03-01", None, None, False))
        self.assertEqual(sum(bool(payload) for _, payload in ha.discovery(doc)), 1)


class ActionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.store = Store(self.tmp / "data")
        self.store.init()
        self.store.save(filters())

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_completion_must_settle_every_due_part(self):
        with self.assertRaisesRegex(ValueError, "Water panel"):
            actions.record_event(self.store, "P-HVAC01", "complete", D(2026, 11, 7),
                                 parts={"Main filter": D(2026, 11, 7)})
        with self.assertRaisesRegex(ValueError, "after the round"):
            actions.record_event(self.store, "P-HVAC01", "complete", D(2026, 11, 7),
                                 parts={"Main filter": D(2026, 11, 8), "Water panel": None})
        with self.assertRaisesRegex(ValueError, "no consumable named Pad"):
            actions.record_event(self.store, "P-HVAC01", "complete", D(2026, 11, 7), parts={"Pad": None})
        it = actions.record_event(self.store, "P-HVAC01", "complete", D(2026, 11, 7),
                                  parts={"Main filter": D(2026, 11, 7), "Water panel": None})
        self.assertEqual(it.history[-1].data["parts"], {"Main filter": "2026-11-07", "Water panel": "skipped"})

    def test_a_part_replaced_in_an_as_needed_round(self):
        it = Item("P-INTR01", "Lamp", origin=D(2026, 1, 1), schedule=AsNeeded())
        it.set_consumables("Bulb @ if needed", D(2026, 1, 1))
        self.store.save(it)
        it = actions.record_event(self.store, "P-INTR01", "complete", D(2026, 11, 7), parts={"Bulb": D(2026, 11, 6)})
        self.assertEqual(replay(it, D(2026, 11, 8)).parts["Bulb"].last, D(2026, 11, 6))

    def test_command_line(self):
        def run(*args):
            return main(["--data", str(self.store.root), *args])
        self.assertEqual(run("complete", "P-HVAC01", "--date", "2026-11-07", "--part", "Main filter=2026-11-07",
                             "--part", "Water panel=2026-10-17"), 0)
        self.assertEqual(run("replaced", "P-HVAC01", "Aux filter", "--date", "2026-11-08"), 0)
        it = self.store.get("P-HVAC01")
        self.assertEqual([e.event for e in it.history[-2:]], ["completed", "replaced"])
        self.assertEqual(it.history[-1].data["parts"], ["Aux filter"])

    def test_home_assistant_and_export(self):
        actions.record_event(self.store, "P-HVAC01", "complete", D(2026, 11, 7),
                             parts={"Main filter": D(2026, 11, 7), "Water panel": D(2026, 10, 17),
                                    "Aux filter": D(2026, 11, 7)})
        doc = ha.status(self.store.get("P-HVAC01"), D(2027, 2, 1))
        parts = {p["name"]: p for p in doc["parts"]}
        self.assertEqual({n: (p["key"], p["next_due"], p["last_replaced"]) for n, p in parts.items()},
                         {"Main filter": ("p_hvac01_main_filter", "2027-03-21", "2026-11-07"),
                          "Water panel": ("p_hvac01_water_panel", "2027-09-21", "2026-10-17"),
                          "Aux filter": ("p_hvac01_aux_filter", "2027-03-21", "2026-11-07")})
        self.assertEqual(doc["percent_remaining"], min(p["percent_remaining"] for p in doc["parts"]))
        topics = dict(m for d in ha.entity_docs(doc) for m in ha.discovery(d))
        main = json.loads(topics["homeassistant/sensor/housemaint_p_hvac01_main_filter/remaining/config"])
        self.assertEqual((main["name"], main["default_entity_id"], main["device"]["identifiers"]),
                         ("Main filter remaining", "sensor.housemaint_p_hvac01_main_filter_remaining",
                          ["housemaint_p_hvac01"]))
        self.assertIn("homeassistant/sensor/housemaint_p_hvac01/remaining/config", topics)  # the task's own
        entry = export.item_status(self.store.get("P-HVAC01"), D(2027, 2, 1))
        self.assertEqual({p["name"]: p["next_due"] for p in entry["parts"]},
                         {"Main filter": "2027-06-20", "Water panel": "2027-12-20", "Aux filter": "2027-06-20"})

    def test_tasks_not_tracked_by_part_are_unchanged(self):
        it = Item("P-HVAC02", "Filter", origin=D(2026, 1, 1), schedule=Seasonal(["fall"]))
        it.set_consumables("Filter: 16x25x1", D(2026, 1, 1))
        self.assertNotIn("parts", ha.status(it, D(2026, 10, 1)))
        self.assertNotIn("parts", export.item_status(it, D(2026, 10, 1)))


try:
    from housemaint.web import create_app
except ImportError:  # Flask not installed
    create_app = None


@unittest.skipIf(create_app is None, "Flask not installed")
class WebTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.store = Store(self.tmp / "data")
        self.store.init()
        it = Item("P-HVAC01", "HVAC filters", origin=date.today() - timedelta(days=400),
                  schedule=Seasonal(["spring", "fall"]))
        it.set_consumables(PARTS, date.today())
        self.store.save(it)
        self.client = create_app(self.store.root).test_client()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def post_if_needed(self):
        """A bulb that's only replaced if needed starts at Not replaced, and stays so unless changed."""
        it = Item("P-APPL01", "Range hood", origin=date.today(), schedule=AsNeeded())  # listed with no round open too
        it.set_consumables("Bulb: G9 @ if needed", date.today())
        self.store.save(it)
        page = self.client.get("/?item=P-APPL01").data.decode()
        self.assertIn('<option value="" selected>Not replaced</option>', page)
        self.client.post("/item/P-APPL01/event", data={"verb": "complete", "part": "Bulb", "part_action": "",
                                                       "part_date": ""})
        self.assertEqual(self.store.get("P-APPL01").history[-1].data["parts"], {})

    def test_complete_and_replace(self):
        page = self.client.get("/?item=P-HVAC01").data
        self.assertIn(b"Record a replacement", page)
        self.assertIn(b'name="part_action"', page)
        r = self.client.post("/item/P-HVAC01/event", data={
            "verb": "complete", "date": date.today().isoformat(),
            "part": ["Main filter", "Water panel", "Aux filter"],
            "part_action": ["replaced", "skipped", "replaced"], "part_date": ["", "", "2026-01-02"]})
        self.assertEqual(r.status_code, 302)
        parts = self.store.get("P-HVAC01").history[-1].data["parts"]
        self.assertEqual(parts, {"Main filter": date.today().isoformat(), "Water panel": "skipped",
                                 "Aux filter": "2026-01-02"})
        self.client.post("/item/P-HVAC01/replaced", data={"part": ["Water panel"], "date": date.today().isoformat()})
        self.assertEqual(self.store.get("P-HVAC01").history[-1].event, "replaced")
        self.post_if_needed()
        self.assertIn(b"Replaced Water panel", self.client.get("/?item=P-HVAC01&tab=history").data)


if __name__ == "__main__":
    unittest.main()
