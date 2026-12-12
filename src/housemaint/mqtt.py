"""Publish consumable status to Home Assistant over MQTT (one-way, out).

The add-on runs `Publisher.run_forever` in a background thread when an MQTT
broker is available (the Mosquitto app; the Supervisor supplies its address
and login). It:
  * connects with a last will that marks every entity unavailable if the
    add-on stops, then announces itself online;
  * publishes the discovery configs, each task's state and the summary for
    other apps (see ha.py), all retained;
  * recomputes them every minute and sends whatever changed, which covers edits
    from the web page, edits made over Samba and the date rolling over;
  * sends everything again when Home Assistant restarts (its "online" message
    on homeassistant/status), and removes the entities of tasks that no longer
    have consumables, remembering what it published in `known_path`;
  * reconnects with a growing pause if the broker goes away.

The client below speaks just enough MQTT 3.1.1 for this (connect, publish at
QoS 0, subscribe, ping), so the add-on needs no extra library.
"""

from __future__ import annotations

import json
import select
import socket
import struct
import time
from collections.abc import Callable
from datetime import date
from pathlib import Path

from . import ha
from .store import Store

KEEPALIVE = 60          # seconds; a ping goes out at half this
REFRESH = 60            # seconds between recomputing the states
BIRTH = "homeassistant/status"


def _string(s: str | bytes) -> bytes:
    """An MQTT length-prefixed string."""
    b = s.encode("utf-8") if isinstance(s, str) else s
    return struct.pack("!H", len(b)) + b


def _packet(kind: int, body: bytes) -> bytes:
    """Fixed header (type and flags, then the remaining length) plus body."""
    n, length = len(body), b""
    while True:
        n, digit = divmod(n, 128)
        length += bytes([digit | (0x80 if n else 0)])
        if not n:
            return bytes([kind]) + length + body


class MqttError(OSError):
    """The broker refused us or the connection broke."""


class Client:
    """A minimal MQTT 3.1.1 client: QoS 0 only, one thread."""

    def __init__(self, host: str, port: int = 1883, username: str | None = None,
                 password: str | None = None, client_id: str = "housemaint",
                 will: tuple[str, str] | None = None) -> None:
        """Settings for connect(); `will` is (topic, payload), published retained if we vanish."""
        self.host, self.port, self.client_id = host, port, client_id
        self.username, self.password, self.will = username, password, will
        self.sock: socket.socket | None = None
        self.buffer = b""
        self.last_sent = 0.0

    def connect(self, timeout: float = 10) -> None:
        """Open the connection and wait for the broker to accept it."""
        flags, payload = 0x02, _string(self.client_id)  # clean session
        if self.will:
            flags |= 0x04 | 0x20  # will, retained, QoS 0
            payload += _string(self.will[0]) + _string(self.will[1])
        if self.username:
            flags |= 0x80
            payload += _string(self.username)
            if self.password:
                flags |= 0x40
                payload += _string(self.password)
        self.sock = socket.create_connection((self.host, self.port), timeout=timeout)
        self._send(_packet(0x10, _string("MQTT") + bytes([4, flags]) + struct.pack("!H", KEEPALIVE) + payload))
        kind, body = self._read(timeout)
        if kind != 0x20 or len(body) < 2 or body[1] != 0:
            raise MqttError(f"broker refused the connection (code {body[1] if len(body) > 1 else '?'})")

    def publish(self, topic: str, payload: str, retain: bool = True) -> None:
        """Send a message (QoS 0)."""
        self._send(_packet(0x30 | (1 if retain else 0), _string(topic) + payload.encode("utf-8")))

    def subscribe(self, topic: str) -> None:
        """Ask for a topic's messages (QoS 0); they arrive through poll()."""
        self._send(_packet(0x82, struct.pack("!H", 1) + _string(topic) + b"\x00"))

    def poll(self, timeout: float) -> list[tuple[str, str]]:
        """Wait up to `timeout` seconds; return the (topic, payload) messages that
        arrived. Pings the broker when the connection has been quiet."""
        if time.monotonic() - self.last_sent > KEEPALIVE / 2:
            self._send(_packet(0xC0, b""))
        messages = []
        ready, _, _ = select.select([self._socket()], [], [], timeout)
        while ready or self._complete():
            kind, body = self._read(0)
            if kind & 0xF0 == 0x30:  # PUBLISH (QoS 0: topic, then payload)
                n = struct.unpack("!H", body[:2])[0]
                messages.append((body[2:2 + n].decode("utf-8"), body[2 + n:].decode("utf-8", "replace")))
            ready = []
        return messages

    def close(self) -> None:
        """Disconnect politely (no last will)."""
        if self.sock:
            try:
                self._send(_packet(0xE0, b""))
            except OSError:
                pass
            self.sock.close()
            self.sock = None

    # -- wire ---------------------------------------------------------------
    def _socket(self) -> socket.socket:
        """The open connection (an OSError, as for a dropped one, if there is none)."""
        if self.sock is None:
            raise OSError("not connected to the MQTT broker")
        return self.sock

    def _send(self, data: bytes) -> None:
        """Write a whole packet."""
        self._socket().sendall(data)
        self.last_sent = time.monotonic()

    def _complete(self) -> bool:
        """Does the buffer already hold a whole packet?"""
        return self._parse() is not None

    def _parse(self) -> tuple[int, bytes, int] | None:
        """(type byte, body, bytes used) for the packet at the start of the buffer."""
        b, n, mult, i = self.buffer, 0, 1, 1
        while True:
            if i >= len(b):
                return None
            n += (b[i] & 0x7F) * mult
            mult *= 128
            i += 1
            if not b[i - 1] & 0x80:
                break
        if len(b) < i + n:
            return None
        return b[0], b[i:i + n], i + n

    def _read(self, timeout: float) -> tuple[int, bytes]:
        """The next packet, reading from the socket as needed."""
        deadline = time.monotonic() + timeout
        while (got := self._parse()) is None:
            sock = self._socket()
            sock.settimeout(max(deadline - time.monotonic(), 0.05) if timeout else 5)
            chunk = sock.recv(4096)
            if not chunk:
                raise MqttError("the broker closed the connection")
            self.buffer += chunk
        kind, body, used = got
        self.buffer = self.buffer[used:]
        return kind, body


class Publisher:
    """Keeps Home Assistant's consumable entities in step with the data folder."""

    def __init__(self, store: Store, make_client: Callable[[], Client], known_path: Path,
                 log: Callable[[str], None] = print, today: Callable[[], date] = date.today) -> None:
        """`make_client` builds an unconnected Client (with the will set)."""
        self.store, self.make_client, self.known_path = store, make_client, known_path
        self.log, self.today = log, today
        self.sent: dict[str, str] = {}  # topic -> payload last published this connection

    def known(self) -> set[str]:
        """Keys whose entities exist in Home Assistant (as far as we know)."""
        try:
            return set(json.loads(self.known_path.read_text()))
        except (OSError, ValueError):
            return set()

    def refresh(self, client: Client, force: bool = False) -> int:
        """Publish whatever changed (everything if `force`); returns how many messages went out."""
        today = self.today()
        docs = ha.states(self.store, today)
        messages = []
        entities = [e for doc in docs for e in ha.entity_docs(doc)]
        for doc in entities:
            messages += ha.discovery(doc)
            messages.append((ha.state_topic(doc["key"]), json.dumps(doc)))
        messages.append((ha.SUMMARY, ha.summary(docs, today)))
        keys = {d["key"] for d in entities}
        gone = self.known() - keys
        for key in gone:
            messages += ha.removal(key) + [(ha.state_topic(key), "")]
        count = 0
        for topic, payload in messages:
            if force or self.sent.get(topic) != payload:
                client.publish(topic, payload)
                self.sent[topic] = payload
                count += 1
        if gone or keys != self.known():
            self.known_path.parent.mkdir(parents=True, exist_ok=True)
            self.known_path.write_text(json.dumps(sorted(keys)))
        return count

    def serve(self, client: Client, stop: Callable[[], bool] = lambda: False) -> None:
        """Run one connection until it breaks or `stop()` says so."""
        client.connect()
        client.publish(ha.AVAILABILITY, "online")
        client.subscribe(BIRTH)
        self.sent.clear()
        self.log(f"MQTT: connected; published {self._refresh(client, force=True)} messages")
        next_refresh = time.monotonic() + REFRESH
        while not stop():
            for topic, payload in client.poll(1.0):
                if topic == BIRTH and payload == "online":  # Home Assistant restarted
                    self.log(f"MQTT: Home Assistant is back; sent {self._refresh(client, force=True)} messages")
            if time.monotonic() >= next_refresh:
                self._refresh(client)
                next_refresh = time.monotonic() + REFRESH

    def _refresh(self, client: Client, force: bool = False) -> int:
        """refresh(), logging (rather than stopping) when the data can't be read."""
        try:
            return self.refresh(client, force)
        except (ValueError, KeyError) as exc:  # e.g. a hand edit broke a file
            self.log(f"MQTT: couldn't read the data ({exc}); will try again")
            return 0

    def run_forever(self, stop: Callable[[], bool] = lambda: False) -> None:
        """serve(), reconnecting after a growing pause (up to 5 minutes)."""
        pause = 5
        while not stop():
            client = self.make_client()
            try:
                self.serve(client, stop)
                pause = 5
            except OSError as exc:
                self.log(f"MQTT: {exc}; retrying in {pause} s")
                time.sleep(pause)
                pause = min(pause * 2, 300)
            finally:
                client.close()
