"""Shared actions: schedule changes over time, projections, and who made each change."""

import shutil
import tempfile
import unittest
from datetime import date
from pathlib import Path

from housemaint import actions
from housemaint.engine import evaluate, replay, upcoming
from housemaint.model import Item, normalize_pages
from housemaint.schedule import Interval, Seasonal
from housemaint.store import Store


class ActionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.store = Store(self.tmp / "data")
        self.store.init()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_create_with_last_done_and_first_log(self):
        it = actions.create_item(self.store, "P", "Filter", date(2026, 10, 9), Interval(90, "days"), type_code="hvac",
                                 last_done=date(2026, 7, 20), first_log="Bought filters", by="Alex",
                                 today=date(2026, 10, 9))
        self.assertEqual(it.id, "P-HVAC01")
        saved = self.store.get("P-HVAC01")
        self.assertEqual(saved.log[0].by, "Alex")
        self.assertEqual(saved.history[0].data["by"], "Alex")
        with self.assertRaises(ValueError):
            actions.create_item(self.store, "R", "Deck", date(2026, 10, 9), Interval(90, "days"))

    def test_backdated_origin_still_shows_created(self):
        it = actions.create_item(self.store, "R", "Gutter guard", date(2026, 4, 17), by="Sam",
                                 today=date(2026, 10, 9))
        self.assertEqual([(e.event, e.date, e.data.get("by")) for e in it.history],
                         [("created", date(2026, 10, 9), "Sam")])
        self.assertIsNone(evaluate(it, date(2026, 9, 20), date(2026, 10, 4)))   # not in the tracker yet
        self.assertEqual(evaluate(it, date(2026, 10, 4), date(2026, 10, 18)).evolution, "Created")
        self.assertEqual(evaluate(it, date(2026, 10, 18), date(2026, 11, 1)).evolution, "No Change")
        same_day = actions.create_item(self.store, "R", "Deck", date(2026, 10, 9), today=date(2026, 10, 9))
        self.assertEqual(same_day.history, [])                    # origin today: nothing to record

    def test_new_repairs_and_improvements_start_with_a_log_entry(self):
        r = actions.create_item(self.store, "R", "Deck", date(2026, 9, 1), by="Sam", today=date(2026, 9, 3))
        q = actions.create_item(self.store, "Q", "Shed power", date(2026, 9, 1), first_log="Planned a circuit ")
        p = actions.create_item(self.store, "P", "Filter", date(2026, 9, 1), Interval(90, "days"), type_code="HVAC")
        self.assertEqual([(e.date, e.entry, e.by) for e in r.log], [(date(2026, 9, 1), "Item created", "Sam")])
        self.assertEqual([e.entry for e in q.log], ["Planned a circuit"])
        self.assertEqual(p.log, [])                                # a P task's log belongs to its rounds

    def test_by_is_stamped_on_everything_a_change_adds(self):
        actions.create_item(self.store, "R", "Deck", date(2026, 9, 1), today=date(2026, 9, 1))
        actions.record_event(self.store, "r001", "complete", date(2026, 10, 1), log="Done", by="Sam")
        it, _ = actions.correct(self.store, "R001", "log", 2, text="Done properly", by="Alex")
        self.assertEqual(it.log[1].by, "Sam")                      # the original author stays
        self.assertEqual([e.data.get("by") for e in it.history], ["Sam", "Alex"])

    def test_unchanged_text_records_nothing(self):
        actions.create_item(self.store, "R", "Deck", date(2026, 9, 1), today=date(2026, 9, 1))
        actions.edit_item(self.store, "R001", {"comments": "Rot at post 3"}, date(2026, 10, 1))
        it, _ = actions.edit_item(self.store, "R001", {"comments": "Rot at post 3\r\n", "reference": "\n", "title": "Deck",
                                                       "origin": date(2026, 9, 1)}, date(2026, 10, 2))
        self.assertEqual(len(it.history), 1)

    def test_schedule_and_consumables_change_together(self):
        d = date(2026, 10, 1)
        actions.create_item(self.store, "P", "Filters", d, Seasonal(["fall"]), type_code="HVAC", today=d,
                            procedure="Swap\r\n", consumables="Panel: #12 @ Fall")
        it = self.store.get("P-HVAC01")
        self.assertEqual((it.procedure, it.consumables_text, it.history), ("Swap", "Panel: #12 @ Fall", []))
        for schedule, parts in ((Seasonal(["spring"]), "Panel: #12 @ Spring"), (Interval(90, "days"), "Panel: #12")):
            it, _ = actions.edit_item(self.store, it.id, {"schedule": schedule, "consumables": parts}, d)
            self.assertEqual((it.schedule, it.consumables_text), (schedule, parts))

    def test_a_refused_edit_changes_nothing(self):
        d = date(2026, 10, 1)
        actions.create_item(self.store, "P", "Filters", d, Interval(90, "days"), type_code="HVAC", today=d)
        before = self.store.get("P-HVAC01").to_dict()
        with self.assertRaisesRegex(ValueError, "different name"):
            actions.edit_item(self.store, "P-HVAC01", {"type_code": "APPL", "title": "New", "consumables": "A\nA"}, d)
        self.assertEqual(self.store.get("P-HVAC01").to_dict(), before)

    def test_unprintable_pdfs_are_refused(self):
        self.store.save(Item("R001", "Deck", date(2026, 9, 1)))
        for data, why in ((b"not a pdf", "not a valid PDF"), (b"%PDF-1.4 /Encrypt 5 0 R", "encrypted")):
            with self.assertRaisesRegex(ValueError, f"manual.PDF is .*{why}"):
                actions.enclose(self.store, "R001", "manual.PDF", data, "", date(2026, 10, 1))
        self.assertEqual(self.store.get("R001").enclosures, [])
        self.assertFalse((self.store.enclosures_dir / "R001").exists())

    def test_pages_to_print(self):
        self.store.save(Item("R001", "Deck", date(2026, 9, 1)))
        for text, stored in (("", ""), ("All", ""), ("none", "none"), (" 1-3, 7", "1-3,7")):
            self.assertEqual(normalize_pages(text), stored)
        for bad in ("0", "3-1", "1-", "-", "a", "1,,2", "1}\\input{x"):
            with self.assertRaises(ValueError):
                normalize_pages(bad)
        when = date(2026, 10, 1)
        with self.assertRaisesRegex(ValueError, "not a PDF"):
            actions.enclose(self.store, "R001", "photo.png", b"", "", when, pages="1-2")
        actions.enclose(self.store, "R001", "photo.png", b"", "", when)
        self.assertNotIn("pages", self.store.get("R001").to_dict()["enclosures"][0])
        _, what = actions.correct(self.store, "R001", "enclosure", 1, title="photo", pages="none")
        self.assertEqual(what, "enclosure 1: pages to print all -> none")
        self.assertEqual(self.store.get("R001").enclosures[0].pages, "none")
        with self.assertRaisesRegex(ValueError, "Nothing to change"):
            actions.correct(self.store, "R001", "enclosure", 1, title="photo", pages="none")

    def test_enclose_from_bytes(self):
        actions.create_item(self.store, "R", "Deck", date(2026, 9, 1), today=date(2026, 9, 1))
        _, enc = actions.enclose(self.store, "R001", "../receipt.pdf", b"%PDF-1.4", "", date(2026, 10, 1))
        self.assertEqual(enc.file, "R001/receipt.pdf")
        self.assertEqual(enc.title, "receipt")
        self.assertTrue((self.store.enclosures_dir / "R001" / "receipt.pdf").exists())

    def test_notes_refused_once_issued(self):
        d = date(2026, 10, 18)
        actions.set_notes(self.store, d, "- one\r\n- two\n")
        self.assertEqual(self.store.report(d).notes, "- one\n- two")
        rec = self.store.report(d)
        rec.issued = "2026-10-18T09:00:00"
        self.store.save_report(rec)
        with self.assertRaises(ValueError):
            actions.add_note(self.store, d, "late")


class RescheduleTests(unittest.TestCase):
    def test_past_rounds_keep_their_labels(self):
        it = Item(id="P-HVAC01", title="Gutters", origin=date(2026, 9, 22), schedule=Seasonal(["fall", "spring"]))
        it.add_event(date(2026, 10, 10), "completed")
        it.reschedule(Interval(90, "days"), date(2026, 11, 1))
        s = replay(it, date(2026, 11, 2))
        self.assertEqual(s.done[0].label, "Fall 2026")
        self.assertEqual(s.round.due, date(2027, 1, 8))           # 90 days after 10/10

    def test_open_round_recalculated_from_last_completion(self):
        it = Item(id="P-HVAC01", title="Filter", origin=date(2026, 1, 1), schedule=Interval(90, "days"))
        it.add_event(date(2026, 7, 20), "completed")
        self.assertEqual(evaluate(it, date(2026, 10, 4), date(2026, 10, 18)).evolution, "Due 10/18")
        it.reschedule(Interval(60, "days"), date(2026, 10, 9))
        row = evaluate(it, date(2026, 10, 4), date(2026, 10, 18))
        self.assertEqual((row.evolution, row.round.due), ("Overdue", date(2026, 9, 18)))
        # Before the change took effect, reports still follow the old schedule.
        self.assertIsNone(evaluate(it, date(2026, 9, 6), date(2026, 9, 20)))

    def test_change_while_delayed_keeps_the_delay(self):
        it = Item(id="P-HVAC01", title="Filter", origin=date(2026, 1, 1), schedule=Interval(90, "days"))
        it.add_event(date(2026, 7, 20), "completed")
        it.add_event(date(2026, 10, 10), "delayed", until="2026-12-01")
        it.reschedule(Interval(60, "days"), date(2026, 10, 12))
        s = replay(it, date(2026, 10, 20))
        self.assertEqual((s.pause.kind, s.round.opens), ("delayed", date(2026, 12, 1)))

    def test_upcoming_projection(self):
        it = Item(id="P-HVAC01", title="Gutters", origin=date(2026, 9, 22), schedule=Seasonal(["fall", "spring"]))
        self.assertEqual([r.label for r in upcoming(it, date(2026, 10, 9))],
                         ["Spring 2027", "Fall 2027", "Spring 2028"])
        it2 = Item(id="P-HVAC02", title="Filter", origin=date(2026, 1, 1), schedule=Interval(90, "days"))
        it2.add_event(date(2026, 7, 20), "completed")
        self.assertEqual([r.due for r in upcoming(it2, date(2026, 10, 9), count=2)],
                         [date(2027, 1, 16), date(2027, 4, 16)])
        it2.add_event(date(2026, 10, 10), "deferred")
        self.assertEqual(upcoming(it2, date(2026, 10, 11)), [])


if __name__ == "__main__":
    unittest.main()
