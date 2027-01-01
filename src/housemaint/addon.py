"""Start-up for the Home Assistant add-on: the container runs `python -m housemaint.addon`.

On every start:
  1. read the add-on's options (/data/options.json, set on its Configuration tab);
  2. take Home Assistant's time zone, so "today" is the household's day;
  3. prepare the data folder (/config, which is /addon_configs/<prefix>_housemaint
     over Samba): create it if needed, version it with git, and commit anything
     that changed while the add-on was stopped (files copied in, hand edits);
  4. copy the report options (QR link, which sheets and enclosures to print) into
     config.json, so a report printed from a PC comes out the same; `{slug}` in
     the QR link becomes this add-on's slug, which Home Assistant derives from
     the repository it was installed from;
  5. start the web page on the ingress port, answering only Home Assistant's
     ingress proxy (create_app also upgrades the data after an update), and log
     what `maint check --compile` finds, so a broken TeX install shows up at once;
  6. publish consumable status to Home Assistant over MQTT (see mqtt.py and
     ha.py) once the Mosquitto broker app is running; until then, ask the
     Supervisor for it every minute, so the order the apps start in doesn't matter;
  7. with the `backup_repo` option set, push the data folder's history to that
     repository daily (push.py), with a deploy key kept in /data/ssh.

`python -m housemaint.addon --self-test` builds a sample report with every
feature the printout uses and seasonal checklists, and opens each web page;
the image build runs it, so a TeX package or a file missing from the image
fails the build rather than the first real report. It also checks that ssh and
ssh-keygen (for Copy on GitHub) are installed.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import date
from pathlib import Path

from .check import run_checks
from .model import Item
from .push import Pusher
from .render import build_checklist, build_defects, compile_pdf, render_pdf
from .schedule import Seasonal
from .store import Store

# Where Home Assistant puts things (the variables are for trying it elsewhere).
OPTIONS = Path(os.environ.get("HOUSEMAINT_OPTIONS", "/data/options.json"))
# Add-on options that are report settings in config.json: (log label, value when the
# option is absent, as Home Assistant leaves a cleared optional field or a new option).
REPORT_OPTIONS = {"qr_link": ("QR link on sheets", ""), "sheets": ("sheets printed", "changed"),
                  "enclosures": ("enclosures printed", "new")}
DATA = Path(os.environ.get("HOUSEMAINT_DATA", "/config"))
# The add-on's private storage (/data): the deploy key and push status go here,
# never in the data folder, which is what gets pushed.
PRIVATE = OPTIONS.parent
PORT = int(os.environ.get("HOUSEMAINT_PORT", "8099"))
# Home Assistant's Supervisor: the ingress proxy and the watchdog connect from here.
SUPERVISOR = "172.30.32.2"
BROKER_CHECK = 60  # seconds between asking the Supervisor for an MQTT broker


def log(message: str) -> None:
    """One line in the add-on's Log tab."""
    print(f"[housemaint] {message}", flush=True)


def read_options(path: Path = OPTIONS) -> dict:
    """The add-on's options ({} when run outside Home Assistant)."""
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


class SupervisorError(Exception):
    """The Supervisor API couldn't answer; the message says why, for the log."""


def _token() -> str | None:
    """The add-on's Supervisor token (from the environment, or where s6-overlay keeps it)."""
    saved = Path("/run/s6/container_environment/SUPERVISOR_TOKEN")
    return os.environ.get("SUPERVISOR_TOKEN") or (saved.read_text().strip() if saved.exists() else None)


def supervisor(path: str) -> dict:
    """GET a Supervisor API path; returns its JSON, or raises SupervisorError."""
    token = _token()
    if not token:
        raise SupervisorError("no Supervisor token (not running as a Home Assistant add-on?)")
    req = urllib.request.Request(f"http://supervisor{path}", headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as exc:
        with exc:
            try:
                message = json.load(exc).get("message")
            except (ValueError, AttributeError):
                message = None
        raise SupervisorError(f"the Supervisor answered {exc.code}" + (f": {message}" if message else ""))
    except (OSError, ValueError) as exc:
        raise SupervisorError(f"couldn't reach the Supervisor ({exc})")


def ha_timezone() -> str | None:
    """Home Assistant's configured time zone (None, logging why, if it can't be read)."""
    try:
        return supervisor("/core/api/config").get("time_zone")
    except SupervisorError as exc:
        log(f"couldn't read Home Assistant's time zone: {exc}")
        return None


def own_slug() -> str | None:
    """This add-on's full slug (e.g. 1a2b3c4d_housemaint), or None, logging why."""
    try:
        reply = supervisor("/addons/self/info")
    except SupervisorError as exc:
        log(f"couldn't read this add-on's slug: {exc}")
        return None
    return reply.get("data", reply).get("slug") or None


def qr_link(option: str, slug: Callable[[], str | None] = own_slug) -> str:
    """The QR link option with `{slug}` filled in; empty (sheets print without
    QR codes) if the slug can't be found, rather than a link that goes nowhere."""
    if "{slug}" not in option:
        return option
    found = slug()
    if not found:
        log("QR link: this add-on's slug is unknown, so sheets print without QR codes")
        return ""
    return option.replace("{slug}", found)


def mqtt_broker() -> tuple[dict | None, str]:
    """(the MQTT broker's host, port and login, "") from the Supervisor,
    or (None, why not)."""
    try:
        reply = supervisor("/services/mqtt")
    except SupervisorError as exc:
        why = str(exc)
        if "not enabled" in why:
            why = "the Mosquitto broker app isn't installed or hasn't started"
        return None, why
    data = reply.get("data", reply)
    return (data, "") if data.get("host") else (None, "the Supervisor gave no broker address")


def wait_for_broker(stop: Callable[[], bool] = lambda: False) -> dict | None:
    """The broker's settings, asking every BROKER_CHECK seconds until there is
    one (None if `stop()` says so first). Logs the reason whenever it changes."""
    said = None
    while not stop():
        broker, why = mqtt_broker()
        if broker:
            return broker
        if why != said:
            log(f"MQTT: no broker yet ({why}); checking every {BROKER_CHECK:.0f} s. Install and start "
                "the Mosquitto broker app to send consumable status to Home Assistant")
            said = why
        time.sleep(BROKER_CHECK)
    return None


def run_mqtt(store: Store, stop: Callable[[], bool] = lambda: False) -> None:
    """Wait for a broker, then publish consumable status to it for good (the mqtt thread)."""
    from .ha import AVAILABILITY
    from .mqtt import Client, Publisher

    broker = wait_for_broker(stop)
    if broker is None:
        return
    log(f"MQTT: publishing consumable status through {broker['host']}")

    def make_client() -> Client:
        """A client for the broker (asking again, in case its login changed),
        marking us offline if we vanish."""
        b = mqtt_broker()[0] or broker
        return Client(b["host"], int(b.get("port", 1883)), b.get("username"), b.get("password"),
                      will=(AVAILABILITY, "offline"))

    Publisher(store, make_client, PRIVATE / "mqtt_published.json", log).run_forever(stop)


def start_mqtt(store: Store, options: dict) -> None:
    """Publish consumable status to Home Assistant in the background, unless turned off."""
    if not options.get("mqtt", True):
        log("MQTT: off in the options")
        return
    threading.Thread(target=run_mqtt, args=(store,), daemon=True, name="mqtt").start()


def setup_push(store: Store, options: dict) -> Pusher | None:
    """Ready to push the data folder to the `backup_repo` repository (its
    run_forever is the push thread); None, logging why, when there's nothing to
    push to or no history to push."""
    repo = (options.get("backup_repo") or "").strip()
    if not repo:
        return None
    if not (options.get("git_history", True) and store.is_git_repo()):
        log("Copy on GitHub: backup_repo is set but git_history is off, so there's no history "
            "to push. Turn git_history on to use it.")
        return None
    pusher = Pusher(store, repo, PRIVATE, log)
    try:
        pusher.setup()
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        log(f"Copy on GitHub: couldn't set up, so nothing will be pushed ({exc})")
        return None
    return pusher


def use_timezone(tz: str | None) -> None:
    """Make date.today() follow `tz` (the container otherwise defaults to UTC)."""
    if tz and os.environ.get("TZ") != tz:
        os.environ["TZ"] = tz
        time.tzset()
    log(f"time zone {os.environ.get('TZ', 'UTC')}; today is {date.today():%m/%d/%Y}")


def prepare(store: Store, options: dict, slug: Callable[[], str | None] = own_slug) -> None:
    """Create and version the data folder, commit outside changes, apply the report options."""
    with store.lock():
        store.init(git=bool(options.get("git_history", True)))
        store.commit("Changes made while the add-on was stopped")
        log(f"data folder {store.root}" + (", versioned with git" if store.is_git_repo() else ""))
        for key, (label, default) in REPORT_OPTIONS.items():
            value = options.get(key) or default
            if key == "qr_link":
                value = qr_link(value, slug)
            if store.config().get(key) != value:
                store.set_config(key, value)
                store.commit(f"{key} set from the add-on options")
                log(f"{label}: {value or 'none'}")


def log_checks(store: Store) -> None:
    """Log `maint check --compile`'s findings."""
    problems = run_checks(store, compile_test=True)
    for p in problems:
        log(str(p))
    log("check: all files look good, and the next report compiles" if not problems
        else f"check: {sum(p.level == 'error' for p in problems)} error(s), see above")


def serve(app, port: int = PORT) -> None:
    """Serve with waitress (falling back to Werkzeug's threaded server)."""
    try:
        from waitress import serve as waitress_serve
    except ImportError:
        from werkzeug.serving import run_simple
        log("waitress not installed; using Werkzeug's server")
        run_simple("0.0.0.0", port, app, threaded=True)
    else:
        waitress_serve(app, host="0.0.0.0", port=port, threads=4)


def self_test() -> int:
    """Build a report, checklists and the Defects report using every printed
    feature, and open every web page; 0 if all of it works."""
    missing = [tool for tool in ("ssh", "ssh-keygen") if not shutil.which(tool)]
    if missing:
        log(f"self-test failed: {' and '.join(missing)} not installed (needed for Copy on GitHub)")
        return 1
    with tempfile.TemporaryDirectory() as tmp:
        store = Store(tmp)
        store.init()
        store.set_config("qr_link", "http://homeassistant.local/hassio/ingress/0123abcd_housemaint/item/{id}")
        d = store.next_report_date(date.today())
        item = Item("R001", "Self-test & 2nd item: 50% ~ #1", origin=d)
        item.add_log(d, "Log entry")
        item.comments = "- bullet\n  - sub-bullet"
        task = Item("P-HVAC01", "Seasonal task", origin=d, schedule=Seasonal(["fall", "spring"]))
        task.set_consumables("Furnace filter: 16x25x1 MERV 8 & #2\nBulb & #1 @ if needed", d)
        item.link(task.id, d)                         # the Related line
        task.link(item.id, d)
        task.procedure = "Step 1\n## If needed: 50% & more\nStep 2"
        defect = Item("D001", "Defect & #1", origin=d, severity="hazard", source="Inspection 50%")
        store.save(item)
        store.save(task)
        store.save(defect)
        sample, warnings = render_pdf(store, d)       # landscape summary, sheets, QR codes
        store.add_enclosure(item, "sample.pdf", sample, "Sample", d, pages="1")
        store.add_enclosure(item, "notes.md", b"# Notes\n\n- [ ] **Task** & 50%\n\n| A | B |\n|---|---|\n| 1 | 2 |\n"
                            b"\n```\ncode\n```\n", "Sample notes", d)
        store.save(item)
        pdf, more = render_pdf(store, d)              # ... plus enclosures (pdfpages; LuaLaTeX's markdown)
        checklists = [compile_pdf(build_checklist(store, season, d).source)   # with and without tasks
                      for season in ("spring", "summer", "fall", "winter")]
        defects = build_defects(store, d, include_closed=True, enclosures="all")
        checklists.append(compile_pdf(defects.source, defects.attachments))
        if warnings or more or not all(p.startswith(b"%PDF") for p in [pdf, *checklists]):
            log(f"self-test failed: {warnings + more}")
            return 1
        from .web import create_app
        client = create_app(tmp).test_client()
        for url in ("/", "/?item=R001&tab=history", "/?item=D001&edit=D001", "/?item=P-HVAC01&tab=procedure&edit=P-HVAC01", "/items", "/schedules", "/reports",
                    "/static/app.css", "/static/app.js", "/item/R001", "/healthz"):
            with client.get(url) as resp:
                if resp.status_code not in (200, 302):
                    log(f"self-test failed: {url} gave {resp.status_code}")
                    return 1
    log("self-test passed: the report compiles with every feature and every page opens")
    return 0


def main() -> int:
    """Run the add-on."""
    if "--self-test" in sys.argv:
        return self_test()
    options = read_options()
    use_timezone(ha_timezone())
    store = Store(DATA)
    prepare(store, options)
    from .web import create_app
    pusher = setup_push(store, options)
    app = create_app(DATA, allowed_peers={SUPERVISOR, "127.0.0.1"}, pusher=pusher)
    threading.Thread(target=log_checks, args=(store,), daemon=True).start()
    if pusher:  # after create_app, which upgrades the data if an update needs that
        threading.Thread(target=pusher.run_forever, daemon=True, name="push").start()
    start_mqtt(store, options)
    log(f"web page on port {PORT}, open it from the Maintenance entry in the sidebar")
    serve(app)
    return 0


if __name__ == "__main__":
    sys.exit(main())
