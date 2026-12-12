"""The Home Assistant add-on: start-up, ingress-only access, QR codes and packaging."""

import os
import re
import shutil
import tempfile
import time
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from housemaint import __version__, addon
from housemaint.model import Item
from housemaint.render import _qr_text, build_packet
from housemaint.store import Store

ROOT = Path(__file__).resolve().parents[1]

try:
    from housemaint.web import create_app
except ImportError:  # Flask not installed
    create_app = None


class AddonTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.store = Store(self.tmp / "config")
        quiet = mock.patch.object(addon, "log")   # keep the add-on's log lines out of test output
        quiet.start()
        self.addCleanup(quiet.stop)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    @unittest.skipUnless(shutil.which("git"), "git not installed")
    def test_prepare_versions_folder_commits_outside_changes_and_sets_link(self):
        options = {"qr_link": "http://ha.local/item/{id}", "git_history": True}
        addon.prepare(self.store, options)
        self.assertTrue(self.store.is_git_repo())
        self.assertEqual(self.store.config()["qr_link"], "http://ha.local/item/{id}")
        self.store.save(Item("R001", "Copied in over Samba"))   # while the add-on was stopped
        addon.prepare(self.store, options)
        log = self.store._git("log", "--format=%s").stdout.splitlines()
        self.assertEqual(log[0], "Changes made while the add-on was stopped")
        self.assertEqual(self.store._git("status", "--porcelain").stdout, "")
        addon.prepare(self.store, {"qr_link": "", "git_history": True})  # option cleared
        self.assertEqual(self.store.config()["qr_link"], "")
        self.store.set_config("sheets", "all")             # e.g. a folder from before the option
        addon.prepare(self.store, {"git_history": True})   # option not set yet: its default applies
        self.assertEqual(self.store.config()["sheets"], "changed")
        addon.prepare(self.store, {"sheets": "all", "enclosures": "all", "git_history": True})
        self.assertEqual(self.store.config()["sheets"], "all")
        self.assertEqual(self.store.config()["enclosures"], "all")

    def test_options_missing_outside_home_assistant(self):
        self.assertEqual(addon.read_options(self.tmp / "none.json"), {})

    def test_time_zone_taken_from_home_assistant(self):
        before = os.environ.get("TZ")
        try:
            addon.use_timezone("Pacific/Kiritimati")                  # UTC+14
            self.assertEqual(time.strftime("%z"), "+1400")
        finally:
            if before is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = before
            time.tzset()
        with mock.patch.dict(os.environ, {}, clear=True), \
             mock.patch.object(addon, "_token", return_value=None):
            self.assertIsNone(addon.ha_timezone())                    # no Supervisor token

    def test_mqtt_broker_from_the_supervisor(self):
        reply = {"result": "ok", "data": {"host": "core-mosquitto", "port": 1883, "username": "addons",
                                          "password": "x", "ssl": False, "protocol": "3.1.1"}}
        with mock.patch.object(addon, "supervisor", return_value=reply):
            self.assertEqual(addon.mqtt_broker()[0]["host"], "core-mosquitto")
        no_app = addon.SupervisorError("the Supervisor answered 400: Service not enabled")
        with mock.patch.object(addon, "supervisor", side_effect=no_app):
            self.assertEqual(addon.mqtt_broker(),
                             (None, "the Mosquitto broker app isn't installed or hasn't started"))

    def test_waits_for_the_broker_and_says_why_it_has_none(self):
        """The add-on may start before Mosquitto (after a reboot, or Mosquitto
        installed later): it keeps asking, logging each new reason once."""
        answers = iter([addon.SupervisorError("the Supervisor answered 400: Service not enabled")] * 3
                       + [addon.SupervisorError("the Supervisor answered 403: No access to mqtt service!"),
                          {"data": {"host": "core-mosquitto", "port": 1883}}])

        def reply(path):
            a = next(answers)
            if isinstance(a, Exception):
                raise a
            return a
        with mock.patch.object(addon, "supervisor", side_effect=reply), \
             mock.patch.object(addon.time, "sleep") as sleep:
            self.assertEqual(addon.wait_for_broker()["host"], "core-mosquitto")
        self.assertEqual(sleep.call_count, 4)
        logged = [c.args[0] for c in addon.log.call_args_list]
        self.assertEqual(len(logged), 2)
        self.assertIn("isn't installed or hasn't started", logged[0])
        self.assertIn("403: No access to mqtt service!", logged[1])
        with mock.patch.object(addon, "supervisor", side_effect=AssertionError):
            self.assertIsNone(addon.wait_for_broker(stop=lambda: True))
        addon.start_mqtt(self.store, {"mqtt": False})                   # off: no thread, just a line
        self.assertIn("off in the options", addon.log.call_args.args[0])

    def test_supervisor_errors_carry_its_message(self):
        import io
        import urllib.error
        with mock.patch.dict(os.environ, {"SUPERVISOR_TOKEN": "t"}):
            body = io.BytesIO(b'{"result": "error", "message": "Service not enabled"}')
            err = urllib.error.HTTPError("http://supervisor/services/mqtt", 400, "Bad Request", {}, body)
            with (mock.patch.object(addon.urllib.request, "urlopen", side_effect=err),
                  self.assertRaisesRegex(addon.SupervisorError, "400: Service not enabled")):
                addon.supervisor("/services/mqtt")
            with (mock.patch.object(addon.urllib.request, "urlopen", side_effect=OSError("no route")),
                  self.assertRaisesRegex(addon.SupervisorError, "couldn't reach the Supervisor")):
                addon.supervisor("/services/mqtt")
            with mock.patch.object(addon.urllib.request, "urlopen", side_effect=OSError("no route")):
                self.assertIsNone(addon.ha_timezone())                  # logged, not raised

    @unittest.skipUnless(shutil.which("pdflatex") and create_app, "needs pdflatex and Flask")
    def test_self_test_passes(self):
        self.assertEqual(addon.self_test(), 0)


class QrTests(unittest.TestCase):
    def test_link_escaped_for_latex(self):
        self.assertEqual(_qr_text("http://ha.local/hassio/ingress/local_housemaint/item/{id}?a=1&b=2%", "R005"),
                         r"http://ha.local/hassio/ingress/local\_housemaint/item/R005?a=1\&b=2\%")
        self.assertEqual(_qr_text("", "R005"), "")

    def test_slug_filled_in_from_home_assistant(self):
        link = "http://ha.local/hassio/ingress/{slug}/item/{id}"
        self.assertEqual(addon.qr_link(link, lambda: "0123abcd_housemaint"),
                         "http://ha.local/hassio/ingress/0123abcd_housemaint/item/{id}")
        with mock.patch.object(addon, "log"):
            self.assertEqual(addon.qr_link(link, lambda: None), "")        # no codes, not a dead link
        self.assertEqual(addon.qr_link("http://ha.local/item/{id}", lambda: self.fail("asked")),
                         "http://ha.local/item/{id}")                   # no {slug}: not looked up

    def test_own_slug_from_the_supervisor(self):
        reply = {"result": "ok", "data": {"slug": "0123abcd_housemaint", "name": "House Maintenance"}}
        with mock.patch.object(addon, "supervisor", return_value=reply) as ask:
            self.assertEqual(addon.own_slug(), "0123abcd_housemaint")
        ask.assert_called_once_with("/addons/self/info")
        with mock.patch.object(addon, "supervisor", side_effect=addon.SupervisorError("no token")), \
                mock.patch.object(addon, "log") as logged:
            self.assertIsNone(addon.own_slug())
        self.assertIn("no token", logged.call_args[0][0])

    def test_prepare_fills_the_slug_into_config(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            store = Store(tmp / "config")
            with mock.patch.object(addon, "log"):
                addon.prepare(store, {"qr_link": "http://ha.local/hassio/ingress/{slug}/item/{id}",
                                      "git_history": False}, slug=lambda: "0123abcd_housemaint")
            self.assertEqual(store.config()["qr_link"],
                             "http://ha.local/hassio/ingress/0123abcd_housemaint/item/{id}")
        finally:
            shutil.rmtree(tmp)

    def test_codes_only_when_a_link_is_set(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            store = Store(tmp)
            store.init()
            store.save(Item("R001", "Deck", origin=date(2026, 10, 10)))
            d = date(2026, 10, 18)
            self.assertNotIn("qrcode", build_packet(store, d).source)
            store.set_config("qr_link", "http://ha.local/item/{id}")
            source = build_packet(store, d).source
            self.assertIn(r"\usepackage{qrcode}", source)
            self.assertIn(r"\qrcode[height=0.8in]{http://ha.local/item/R001}", source)
        finally:
            shutil.rmtree(tmp)


@unittest.skipIf(create_app is None, "Flask not installed")
class IngressTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        store = Store(self.tmp / "data")
        store.init()
        store.save(Item("R005", "Basement Door", origin=date(2026, 4, 17)))
        self.client = create_app(store.root, allowed_peers={addon.SUPERVISOR}).test_client()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def get(self, url, peer=addon.SUPERVISOR, **headers):
        return self.client.get(url, environ_base={"REMOTE_ADDR": peer}, headers=headers)

    def test_only_the_ingress_proxy_gets_in(self):
        with self.get("/healthz") as r:
            self.assertEqual((r.status_code, r.data), (200, b"ok"))
        with self.get("/", peer="192.168.1.50") as r:
            self.assertEqual(r.status_code, 403)

    def test_qr_deep_link_opens_the_item_under_the_ingress_path(self):
        with self.get("/item/r005", **{"X-Ingress-Path": "/api/hassio_ingress/tok"}) as r:
            self.assertEqual(r.status_code, 302)
            self.assertTrue(r.headers["Location"].endswith("/api/hassio_ingress/tok/?item=R005"))


class PackagingTests(unittest.TestCase):
    def test_addon_version_matches_program(self):
        config = (ROOT / "addon" / "config.yaml").read_text(encoding="utf-8")
        self.assertEqual(re.search(r'^version: "([^"]+)"', config, re.MULTILINE)[1], __version__)

    def test_dockerfile_builds_the_release_with_pinned_parts(self):
        dockerfile = (ROOT / "addon" / "Dockerfile").read_text(encoding="utf-8")
        self.assertRegex(dockerfile, r"FROM \S+:\S+")                       # a pinned base image
        self.assertEqual(re.search(r"^ARG BUILD_VERSION=(\S+)$", dockerfile, re.MULTILINE)[1], __version__)
        self.assertIn('--branch "v${BUILD_VERSION}"', dockerfile)          # the tagged release
        self.assertIn("--self-test", dockerfile)
        for line in (ROOT / "addon" / "requirements.txt").read_text().splitlines():
            if line and not line.startswith("#"):
                self.assertIn("==", line)                                  # exact versions only

    def test_image_pins_match_the_lock(self):
        """The image installs requirements.txt; the tests run on poetry.lock: the same versions."""
        import tomllib
        with (ROOT / "poetry.lock").open("rb") as fh:
            locked = {p["name"].lower(): p["version"] for p in tomllib.load(fh)["package"]}
        for line in (ROOT / "addon" / "requirements.txt").read_text().splitlines():
            if line and not line.startswith("#"):
                name, version = line.split("==")
                self.assertEqual(locked.get(name.lower()), version, name)

    def test_repository_has_what_home_assistant_reads(self):
        self.assertTrue((ROOT / "repository.yaml").exists())
        for name in ("config.yaml", "Dockerfile", "requirements.txt", "fetch_fonts.py", "DOCS.md",
                     "CHANGELOG.md", "icon.png", "logo.png"):
            self.assertTrue((ROOT / "addon" / name).exists(), name)
        changelog = (ROOT / "addon" / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn(f"## {__version__}\n", changelog)                   # an entry for this release

if __name__ == "__main__":
    unittest.main()
