"""Consumable status for Home Assistant: the numbers, the discovery messages,
and the MQTT conversation (against a small fake broker)."""

import json
import shutil
import socket
import struct
import tempfile
import threading
import time
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from housemaint import actions, ha, mqtt
from housemaint.model import Item
from housemaint.schedule import AsNeeded, Interval, Seasonal
from housemaint.store import Store

D = date


def filter_task(**kw) -> Item:
    """A 30-day furnace filter, last changed 10/05 (next due 11/04)."""
    it = Item("P-HVAC02", "Replace Furnace Filter", origin=D(2026, 9, 1), schedule=Interval(30, "days"), **kw)
    it.add_event(D(2026, 10, 5), "completed")
    it.set_consumables("Furnace filter: 16x25x1 MERV 8\n\nHumidifier pad", D(2026, 10, 5))
    return it


class StatusTests(unittest.TestCase):
    def test_interval_filter(self):
        doc = ha.status(filter_task(), D(2026, 10, 21))
        self.assertEqual({k: doc[k] for k in ("last_replaced", "next_due", "days_remaining", "percent_remaining",
                                              "days_overdue", "due", "key")},
                         {"last_replaced": "2026-10-05", "next_due": "2026-11-04", "days_remaining": 14,
                          "percent_remaining": 47, "days_overdue": 0, "due": False, "key": "p_hvac02"})
        self.assertEqual(doc["consumables"], [{"name": "Furnace filter", "part": "16x25x1 MERV 8"},
                                              {"name": "Humidifier pad", "part": ""}])

    def test_percent_stops_at_zero_when_overdue(self):
        doc = ha.status(filter_task(), D(2026, 11, 10))
        self.assertEqual((doc["percent_remaining"], doc["days_remaining"], doc["days_overdue"], doc["due"]),
                         (0, 0, 6, True))

    def test_fresh_replacement_is_full(self):
        it = filter_task()
        it.add_event(D(2026, 11, 1), "completed")
        self.assertEqual(ha.status(it, D(2026, 11, 1))["percent_remaining"], 100)
        it.add_event(D(2026, 11, 2), "skipped")                    # a skip replaces nothing
        self.assertEqual(ha.status(it, D(2026, 11, 2))["last_replaced"], "2026-11-01")

    def test_seasonal_counts_down_its_life(self):
        it = Item("P-HVAC03", "Humidifier pad", origin=D(2026, 1, 1), schedule=Seasonal(["fall"]))
        it.add_event(D(2026, 10, 1), "completed")                  # next: Fall 2027, from 09/21/2027
        doc = ha.status(it, D(2027, 3, 1))                         # a year's life: 151 days used
        self.assertEqual((doc["next_due"], doc["due"], doc["percent_remaining"]),
                         ("2027-09-21", False, round(100 * (1 - 151 / 365.25))))
        doc = ha.status(it, D(2027, 10, 1))                        # in season: due, not overdue
        self.assertEqual((doc["due"], doc["days_overdue"], doc["percent_remaining"]), (True, 0, 0))

    def test_a_part_can_wear_out_before_its_season(self):
        it = Item("P-HVAC04", "Filters", origin=D(2026, 1, 1), schedule=Seasonal(["spring", "fall"]))
        it.set_consumables("Main: 20x25x4\nAux: 16x20x1 @ Spring", D(2026, 1, 1))
        it.add_event(D(2026, 11, 7), "completed", parts={"Main": "2026-11-07", "Aux": "2026-11-07"})
        it.add_event(D(2027, 4, 1), "completed", parts={"Main": "2027-04-01", "Aux": "skipped"})
        parts = {p["name"]: p for p in ha.status(it, D(2027, 12, 1))["parts"]}
        self.assertEqual((parts["Aux"]["percent_remaining"], parts["Aux"]["due"], parts["Aux"]["next_due"]),
                         (0, False, "2028-03-21"))                 # a year's life used; due next spring
        self.assertEqual(parts["Main"]["percent_remaining"], 0)    # six months' life, past due in Fall
        self.assertEqual(ha.status(it, D(2027, 10, 1))["days_overdue"], 0)

    def test_paused_as_needed_and_cancelled(self):
        it = filter_task()
        it.add_event(D(2026, 10, 10), "deferred")
        doc = ha.status(it, D(2026, 10, 21))
        self.assertEqual((doc["paused"], doc["next_due"], doc["percent_remaining"]), (True, None, None))
        it.add_event(D(2026, 10, 12), "cancelled")
        self.assertIsNone(ha.status(it, D(2026, 10, 21)))
        idle = Item("P-APPL01", "Range hood filter", origin=D(2026, 1, 1), schedule=AsNeeded())
        self.assertIsNone(ha.status(idle, D(2026, 10, 21))["percent_remaining"])

    def test_key_survives_a_change_of_type(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            store = Store(tmp)
            store.init()
            store.save(filter_task())
            it, _ = actions.edit_item(store, "P-HVAC02", {"type_code": "APPL"}, D(2026, 10, 21))
            self.assertEqual((it.id, ha.key_of(it)), ("P-APPL01", "p_hvac02"))
        finally:
            shutil.rmtree(tmp)

    def test_discovery_and_removal_messages(self):
        msgs = dict(ha.discovery(ha.status(filter_task(), D(2026, 10, 21))))
        remaining = json.loads(msgs["homeassistant/sensor/housemaint_p_hvac02/remaining/config"])
        self.assertEqual((remaining["unique_id"], remaining["unit_of_measurement"], remaining["state_topic"]),
                         ("housemaint_p_hvac02_remaining", "%", "housemaint/consumable/p_hvac02/state"))
        self.assertEqual(remaining["default_entity_id"], "sensor.housemaint_p_hvac02_remaining")
        self.assertEqual(remaining["json_attributes_topic"], remaining["state_topic"])
        self.assertEqual(remaining["device"]["name"], "Replace Furnace Filter")
        due = json.loads(msgs["homeassistant/binary_sensor/housemaint_p_hvac02/due/config"])
        self.assertNotIn("json_attributes_topic", due)
        self.assertEqual(len(msgs), 4)
        self.assertTrue(all(payload == "" for _, payload in ha.removal("p_hvac02")))


class FakeBroker:
    """Accepts one MQTT client at a time and records what it sends; written from the
    MQTT 3.1.1 spec independently of the client under test."""

    def __init__(self):
        self.server = socket.socket()
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(1)
        self.port = self.server.getsockname()[1]
        self.published, self.connects, self.subscriptions = [], [], []
        self.conn = None
        threading.Thread(target=self._run, daemon=True).start()

    def _recv_exact(self, n):
        data = b""
        while len(data) < n:
            chunk = self.conn.recv(n - len(data))
            if not chunk:
                raise ConnectionError
            data += chunk
        return data

    def _packet(self):
        first = self._recv_exact(1)[0]
        length, shift = 0, 0
        while True:
            byte = self._recv_exact(1)[0]
            length |= (byte & 0x7F) << shift
            shift += 7
            if byte < 0x80:
                break
        return first, self._recv_exact(length)

    @staticmethod
    def _str(body, i):
        n = struct.unpack(">H", body[i:i + 2])[0]
        return body[i + 2:i + 2 + n], i + 2 + n

    def _run(self):
        while True:
            try:
                self.conn, _ = self.server.accept()
            except OSError:
                return
            try:
                while True:
                    first, body = self._packet()
                    kind = first >> 4
                    if kind == 1:                                   # CONNECT
                        name, i = self._str(body, 0)
                        level, flags = body[i], body[i + 1]
                        keepalive = struct.unpack(">H", body[i + 2:i + 4])[0]
                        i += 4
                        client_id, i = self._str(body, i)
                        info = {"protocol": name, "level": level, "keepalive": keepalive, "id": client_id}
                        if flags & 0x04:
                            info["will_topic"], i = self._str(body, i)
                            info["will"], i = self._str(body, i)
                            info["will_retain"] = bool(flags & 0x20)
                        if flags & 0x80:
                            info["user"], i = self._str(body, i)
                        if flags & 0x40:
                            info["password"], i = self._str(body, i)
                        self.connects.append(info)
                        self.conn.sendall(bytes([0x20, 2, 0, 0]))
                    elif kind == 3:                                 # PUBLISH, QoS 0
                        topic, i = self._str(body, 0)
                        self.published.append((topic.decode(), body[i:].decode(), bool(first & 1)))
                    elif kind == 8:                                 # SUBSCRIBE
                        topic, _ = self._str(body, 2)
                        self.subscriptions.append(topic.decode())
                        self.conn.sendall(bytes([0x90, 3]) + body[:2] + b"\x00")
                    elif kind == 12:                                # PINGREQ
                        self.conn.sendall(bytes([0xD0, 0]))
                    elif kind == 14:                                # DISCONNECT
                        break
            except (ConnectionError, OSError):
                pass
            finally:
                self.conn.close()

    def send(self, topic, payload):
        """Deliver a message to the client."""
        body = struct.pack(">H", len(topic)) + topic.encode() + payload.encode()
        self.conn.sendall(bytes([0x30, len(body)]) + body)

    def topics(self, since=0):
        return {t: p for t, p, _ in self.published[since:]}

    def close(self):
        self.server.close()


class PublisherTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.store = Store(self.tmp / "data")
        self.store.init()
        self.store.save(filter_task())
        self.store.save(Item("P-EXTR01", "Gutters", origin=D(2026, 1, 1), schedule=Seasonal(["fall"])))  # none
        self.broker = FakeBroker()
        self.today = D(2026, 10, 21)
        self.logs = []
        make = lambda: mqtt.Client("127.0.0.1", self.broker.port, "addons", "secret",
                                   will=(ha.AVAILABILITY, "offline"))
        self.pub = mqtt.Publisher(self.store, make, self.tmp / "known.json", self.logs.append, lambda: self.today)
        self.stop = False
        patch = mock.patch.object(mqtt, "REFRESH", 0.2)
        patch.start()
        self.addCleanup(patch.stop)

    def tearDown(self):
        self.stop = True
        time.sleep(1.2)
        self.broker.close()
        shutil.rmtree(self.tmp)

    def wait_for(self, check, timeout=5):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if check():
                return
            time.sleep(0.05)
        self.fail("timed out")

    def test_publishes_entities_state_and_summary(self):
        threading.Thread(target=self.pub.run_forever, args=(lambda: self.stop,), daemon=True).start()
        self.wait_for(lambda: "housemaint/consumables" in self.broker.topics())
        conn = self.broker.connects[0]
        self.assertEqual((conn["protocol"], conn["level"], conn["user"], conn["password"]),
                         (b"MQTT", 4, b"addons", b"secret"))
        self.assertEqual((conn["will_topic"], conn["will"], conn["will_retain"]),
                         (b"housemaint/status", b"offline", True))
        self.assertEqual(self.broker.subscriptions, ["homeassistant/status"])
        topics = self.broker.topics()
        self.assertEqual(topics["housemaint/status"], "online")
        self.assertEqual(json.loads(topics["housemaint/consumable/p_hvac02/state"])["percent_remaining"], 47)
        summary = json.loads(topics["housemaint/consumables"])
        self.assertEqual([t["task_id"] for t in summary["tasks"]], ["P-HVAC02"])   # gutters list none
        self.assertEqual(sum("/config" in t for t in topics), 4)
        self.assertTrue(all(retain for _, _, retain in self.broker.published))

        # Home Assistant restarts: everything again.
        sent = len(self.broker.published)
        self.broker.send("homeassistant/status", "online")
        self.wait_for(lambda: len(self.broker.published) >= sent + 6)

        # A day later only the changed state and summary go out.
        sent = len(self.broker.published)
        self.today = D(2026, 10, 22)
        self.wait_for(lambda: "housemaint/consumables" in self.broker.topics(sent))
        later = self.broker.topics(sent)
        self.assertEqual(json.loads(later["housemaint/consumable/p_hvac02/state"])["days_remaining"], 13)
        self.assertFalse(any("/config" in t for t in later))

        # Consumables removed: the entities are deleted.
        sent = len(self.broker.published)
        actions.edit_item(self.store, "P-HVAC02", {"consumables": ""}, self.today)
        self.wait_for(lambda: "homeassistant/sensor/housemaint_p_hvac02/remaining/config" in self.broker.topics(sent))
        self.assertEqual(self.broker.topics(sent)["homeassistant/sensor/housemaint_p_hvac02/remaining/config"], "")
        self.assertEqual(json.loads((self.tmp / "known.json").read_text()), [])

    def test_reconnects_after_the_broker_drops(self):
        with mock.patch.object(mqtt.time, "sleep", lambda s: None):
            threading.Thread(target=self.pub.run_forever, args=(lambda: self.stop,), daemon=True).start()
            self.wait_for(lambda: len(self.broker.connects) == 1 and self.broker.conn is not None)
            time.sleep(0.3)
            self.broker.conn.shutdown(socket.SHUT_RDWR)
            self.wait_for(lambda: len(self.broker.connects) == 2)
        self.assertTrue(any("retrying" in line for line in self.logs))

    def test_add_on_starts_publishing_once_mosquitto_appears(self):
        """The add-on's MQTT thread: no broker at first, then the Supervisor names one."""
        from housemaint import addon
        replies = iter([addon.SupervisorError("the Supervisor answered 400: Service not enabled")] * 2)

        def supervisor(path):
            for err in replies:
                raise err
            return {"result": "ok", "data": {"host": "127.0.0.1", "port": self.broker.port,
                                             "username": "addons", "password": "secret"}}
        with mock.patch.object(addon, "supervisor", side_effect=supervisor), \
             mock.patch.object(addon, "log", self.logs.append), \
             mock.patch.object(addon, "PRIVATE", self.tmp), \
             mock.patch.object(addon, "BROKER_CHECK", 0.05):
            threading.Thread(target=addon.run_mqtt, args=(self.store, lambda: self.stop), daemon=True).start()
            self.wait_for(lambda: "housemaint/consumables" in self.broker.topics())
        self.assertEqual(self.broker.connects[0]["user"], b"addons")
        self.assertEqual(sum("no broker yet" in line for line in self.logs), 1)
        self.assertTrue((self.tmp / "mqtt_published.json").exists())


if __name__ == "__main__":
    unittest.main()
