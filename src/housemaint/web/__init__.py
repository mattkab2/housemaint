"""The web page: a small Flask app over the same data folder and actions as the CLI.

Run it with `maint serve`, or as the Home Assistant add-on (housemaint.addon).
There it sits behind ingress, which adds two things this app uses:
    X-Ingress-Path        the URL prefix the app is served under
    X-Remote-User-*       who is signed in to Home Assistant (recorded as `by`)
and only accepts connections from the ingress proxy (`allowed_peers`).
Every change goes through housemaint.actions, so it is locked, saved and
committed exactly as from the command line. Pages are server-rendered; each
form posts, and the response redirects back to the page it came from.
Under the add-on, `pusher` (push.py) adds the Reports page's "Copy on GitHub" panel.
"""

from __future__ import annotations

import io
import os
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode

from flask import (
    Flask,
    abort,
    flash,
    g,
    redirect,
    render_template,
    request,
    send_file,
    url_for,
)
from werkzeug.wrappers import Response

from .. import __version__, actions
from ..dates import long, parse_date, short
from ..engine import (
    build_summary,
    due_parts,
    evaluate,
    pause_at,
    replay,
    upcoming,
    window,
)
from ..migrate import DATA_VERSION, migrate
from ..model import CATEGORIES, CYCLE_STATUSES, SEVERITIES, TEXT_FIELDS, Item
from ..render import (
    PRINTABLE,
    LatexError,
    build_checklist,
    build_defects,
    compile_pdf,
    render_pdf,
)
from ..schedule import (
    UNITS,
    Annual,
    AsNeeded,
    Interval,
    Schedule,
    Seasonal,
    describe_days,
)
from ..seasons import CODES, NAMES, ORDER, next_occurrence
from ..store import LockError, Store


class _IngressPrefix:
    """WSGI middleware: serve under the path Home Assistant's ingress proxy gives."""

    def __init__(self, app):
        """Wrap the Flask WSGI app."""
        self.app = app

    def __call__(self, environ, start_response):
        """Move X-Ingress-Path into SCRIPT_NAME so generated URLs include it."""
        prefix = environ.get("HTTP_X_INGRESS_PATH", "").rstrip("/")
        if prefix:
            environ["SCRIPT_NAME"] = prefix
        return self.app(environ, start_response)


def create_app(data: str | os.PathLike, allowed_peers: set[str] | None = None, pusher=None) -> Flask:
    """The web app for the data folder at `data`. With `allowed_peers`, requests
    from any other address are refused. `pusher` (a push.Pusher) shows the
    Copy on GitHub panel and its Push now button."""
    app = Flask(__name__)
    app.secret_key = os.urandom(24)
    app.config["MAX_CONTENT_LENGTH"] = 50 * 1024 * 1024  # enclosures
    app.wsgi_app = _IngressPrefix(app.wsgi_app)  # type: ignore[method-assign]  # Flask's documented middleware hook
    store = Store(data)
    for line in migrate(store):  # after an update; a NewerDataError stops start-up
        app.logger.warning(line)

    app.jinja_env.filters.update(short=short, long=long, stamp=_stamp)
    app.jinja_env.globals.update(describe_event=describe_event, describe_days=describe_days)
    app.jinja_env.globals.update(CATEGORIES=CATEGORIES, TEXT_FIELDS=TEXT_FIELDS, CODES=CODES, SEVERITIES=SEVERITIES,
                                 NAMES=NAMES, SEASONS=ORDER, UNITS=UNITS, STATUSES=CYCLE_STATUSES)

    static = app.static_folder  # Flask always sets it; typed optional
    local_fonts = static is not None and (Path(static) / "fonts" / "plex.css").exists()  # saved by the add-on build

    @app.before_request
    def _setup() -> Response | None:
        """Refuse other machines and cross-site form posts; identify the user."""
        if allowed_peers is not None and request.remote_addr not in allowed_peers:
            abort(403)
        g.user = (request.headers.get("X-Remote-User-Display-Name")
                  or request.headers.get("X-Remote-User-Name") or os.environ.get("HOUSEMAINT_USER"))
        g.today = date.today()
        if request.method == "POST" and request.headers.get("Sec-Fetch-Site", "same-origin") not in (
                "same-origin", "none"):
            abort(403)
        return None

    @app.context_processor
    def _globals() -> dict[str, Any]:
        """Values every page uses."""
        return {"user": g.user, "today": g.today, "initials": _initials(g.user),
                "version": __version__, "data_format": DATA_VERSION, "local_fonts": local_fonts,
                "types": store.config()["ongoing_types"],
                "next_report": store.next_report_date(g.today)}

    @app.errorhandler(ValueError)
    @app.errorhandler(KeyError)
    @app.errorhandler(LockError)
    @app.errorhandler(LatexError)
    def _problem(exc: Exception) -> Response:
        """Show what went wrong on the page the form came from."""
        flash(exc.args[0] if isinstance(exc, KeyError) and exc.args else str(exc), "error")
        return redirect(_back())

    # ------------------------------------------------------------ pages
    @app.get("/healthz")
    def healthz() -> str:
        """For Home Assistant's watchdog: the app is up and the data folder readable."""
        store.config()
        return "ok"

    @app.get("/item/<item_id>")
    def item_link(item_id: str) -> Response:
        """Where a sheet's QR code points: the item's panel on the overview."""
        return redirect(url_for("overview", item=store.get(item_id).id))

    @app.get("/")
    def overview() -> str:
        """The live version of the next report."""
        d = store.next_report_date(g.today)
        summary = build_summary(store, d)
        return render_template("overview.html", summary=summary, page="overview",
                               missed=store.missed_reports(g.today), **_panel(store))

    @app.get("/items")
    def items() -> str:
        """Every item, searchable, including closed ones."""
        q, cat, state = request.args.get("q", "").strip(), request.args.get("cat", ""), request.args.get("state", "")
        lead = store.lead
        rows = []
        for item in store.items():
            s = replay(item, g.today, lead)
            st = "closed" if s.closed else "paused" if s.pause else "open"
            if (cat and item.prefix != cat) or (state and st != state) or (q and not _matches(item, q)):
                continue
            last = max([e.date for e in item.log] + [e.date for e in item.numbered_events()], default=item.origin)
            rows.append({"item": item, "state": st, "s": s, "last": last})
        return render_template("items.html", rows=rows, q=q, cat=cat, state=state, page="items",
                               **_panel(store))

    @app.get("/schedules")
    def schedules() -> str:
        """Every recurring item's schedule, open round and next rounds."""
        lead = store.lead
        rows = []
        for item in store.items():
            if item.recurring:
                s = replay(item, g.today, lead)
                rows.append({"item": item, "s": s, "next": upcoming(item, g.today, lead),
                             "overdue": bool(s.round and not s.pause and g.today > s.round.deadline)})
        edit = request.args.get("edit")
        return render_template("schedules.html", rows=rows, page="schedules",
                               editing=store.get(edit) if edit else None, **_panel(store))

    @app.get("/reports")
    @app.get("/reports/<d>")
    def reports(d: str | None = None) -> str:
        """The upcoming report, any missed ones (past dates on the cadence that were
        never issued, which can still be issued) and the issued ones."""
        upcoming_date = store.next_report_date(g.today)
        chosen = date.fromisoformat(d) if d else upcoming_date
        records = [r for r in reversed(store.reports()) if r.issued]
        rec = store.report(chosen)
        start, _ = window(store, chosen)
        legacy = rec.issued and not rec.pdf  # from the old system: show the stored rows
        seasons = sorted((next_occurrence(s, g.today) for s in ORDER), key=lambda o: o.index)
        return render_template("reports.html", page="reports", records=records, rec=rec, chosen=chosen,
                               seasons=seasons, missed=store.missed_reports(g.today),
                               upcoming_date=upcoming_date, window_start=start,
                               cfg=store.config(),
                               known={i.id for i in store.items()} | set(store.former_ids()) if legacy else set(),
                               legacy_rows={p: [r for r in rec.rows if r["id"][:1] == p]
                                            for p, cat in CATEGORIES.items() if cat.biweekly},
                               summary=None if rec.issued else build_summary(store, chosen),
                               copy=pusher.panel() if pusher else None)

    @app.get("/reports/<d>/pdf")
    def report_pdf(d: str) -> Response:
        """The issued PDF, or a freshly built preview of an upcoming report
        (with the sheets and enclosures chosen on the Reports page)."""
        rec = store.report(date.fromisoformat(d))
        if rec.issued and rec.pdf and (store.reports_dir / rec.pdf).exists():
            return send_file(store.reports_dir / rec.pdf, mimetype="application/pdf")
        pdf, _ = render_pdf(store, rec.date, request.args.get("sheets") or None,
                            request.args.get("enclosures") or None)
        return send_file(io.BytesIO(pdf), mimetype="application/pdf", max_age=0)

    @app.get("/checklist")
    def checklist() -> Response:
        """The seasonal checklist PDF (built on request, never stored)."""
        season = request.args.get("season", "")
        if season not in ORDER:
            abort(400)
        occ = next_occurrence(season, g.today)
        pdf = compile_pdf(build_checklist(store, season, g.today).source)
        name = f"checklist-{occ.season}-{occ.year}.pdf"
        return send_file(io.BytesIO(pdf), mimetype="application/pdf", download_name=name, max_age=0)

    @app.get("/defects")
    def defects() -> Response:
        """The Defects report PDF (built on request, never stored)."""
        include_closed = bool(request.args.get("all"))
        packet = build_defects(store, g.today, include_closed, request.args.get("enclosures") or "none")
        name = f"defects-{g.today.isoformat()}.pdf"
        return send_file(io.BytesIO(compile_pdf(packet.source, packet.attachments)), mimetype="application/pdf",
                         download_name=name, max_age=0)

    @app.get("/item/<item_id>/files/<int:n>")
    def enclosure(item_id: str, n: int) -> Response:
        """Download or view one enclosure (Markdown as plain text, so it opens in the browser)."""
        item = store.get(item_id)
        enc = item.nth(item.enclosures, n, "enclosure")
        text = PRINTABLE.get(Path(enc.file).suffix.lower()) == "markdown"
        return send_file(store.enclosures_dir / enc.file, download_name=Path(enc.file).name,
                         mimetype="text/plain" if text else None)

    # ------------------------------------------------------------ changes
    @app.post("/items/new")
    def new_item() -> Response:
        """Create an item from the New item dialog."""
        f = request.form
        recurring, defect = f.get("category") == "P", f.get("category") == "D"
        item = actions.create_item(
            store, f.get("category", ""), f.get("title", ""), _form_date(f, "origin") or g.today,
            _schedule_from(f) if recurring else None,
            _form_date(f, "last_done") if recurring else None, f.get("first_log", ""), by=g.user,
            today=g.today, type_code=f.get("type_code", "") if recurring else "",
            severity=f.get("severity", "") if defect else "", source=f.get("source", "") if defect else "")
        flash(f"Created {item.id}: {item.title}")
        if f.get("link_to"):
            actions.link(store, item.id, f["link_to"], g.today, by=g.user)
            flash(f"Linked to {f['link_to']}")
        if f.get("another"):
            return redirect(_back(item=None, new=f.get("category")))
        return redirect(_back(item=item.id))

    @app.post("/item/<item_id>/log")
    def add_log(item_id: str) -> Response:
        """Add a log entry."""
        actions.add_log(store, item_id, request.form.get("text", ""), _form_date(request.form, "date") or g.today,
                        by=g.user)
        return redirect(_back(item=item_id))

    @app.post("/item/<item_id>/event")
    def event(item_id: str) -> Response:
        """Complete, close, cancel, reopen, skip, defer, delay or resume."""
        f = request.form
        verb = f.get("verb", "")
        if verb not in actions.EVENT_VERBS:
            abort(400)
        when = _form_date(f, "date") or g.today
        actions.record_event(store, item_id, verb, when, f.get("log", ""), _form_date(f, "until"), by=g.user,
                             parts=_parts_from(f, when) if verb == "complete" and "part" in f else None)
        flash(f"{item_id.upper()}: {actions.EVENT_VERBS[verb]}")
        return redirect(_back(item=item_id))

    @app.post("/item/<item_id>/replaced")
    def replaced(item_id: str) -> Response:
        """Record consumables replaced between rounds."""
        f = request.form
        actions.record_replacement(store, item_id, f.getlist("part"), _form_date(f, "date") or g.today,
                                   f.get("log", ""), by=g.user)
        flash(f"{item_id.upper()}: replacement recorded")
        return redirect(_back(item=item_id))

    @app.post("/item/<item_id>/status")
    def status(item_id: str) -> Response:
        """Set a P round's status."""
        actions.set_status(store, item_id, request.form.get("status", ""), g.today, by=g.user)
        return redirect(_back(item=item_id))

    @app.post("/item/<item_id>/link")
    def link(item_id: str) -> Response:
        """Link the item to another, or (remove=1) unlink them."""
        other, remove = request.form.get("other", ""), bool(request.form.get("remove"))
        if not other:
            raise ValueError("Choose the item to link to")
        a, b = actions.link(store, item_id, other, g.today, by=g.user, remove=remove)
        flash(f"{a.id} and {b.id} " + ("are no longer linked" if remove else "are linked"))
        return redirect(_back(item=a.id))

    @app.post("/item/<item_id>/defect")
    def defect(item_id: str) -> Response:
        """Change a defect's severity and source."""
        f = request.form
        item = actions.set_defect(store, item_id, f.get("severity", ""), f.get("source", ""), g.today, by=g.user)
        flash(f"{item.id}: severity and source saved")
        return redirect(_back(item=item.id))

    @app.post("/item/<item_id>/text")
    def text(item_id: str) -> Response:
        """Save the Notes tab: the text sections sent (the page sends those that were edited)."""
        texts = {name: request.form[name] for name in TEXT_FIELDS if name in request.form}
        if texts:
            actions.set_texts(store, item_id, texts, g.today, by=g.user)
        flash("Notes saved" if texts else "Nothing was changed")
        return redirect(_back(item=item_id, tab="notes"))

    @app.post("/item/<item_id>/rename")
    def rename(item_id: str) -> Response:
        """Change the title."""
        actions.rename(store, item_id, request.form.get("title", ""), g.today, by=g.user)
        return redirect(_back(item=item_id))

    @app.post("/item/<item_id>/files")
    def upload(item_id: str) -> Response:
        """Attach uploaded files; one that's refused doesn't stop the others."""
        files = [f for f in request.files.getlist("file") if f.filename]
        if not files:
            raise ValueError("Choose a file to attach")
        attached = 0
        for f in files:
            try:
                actions.enclose(store, item_id, f.filename or "", f.read(), request.form.get("title", "")
                                if len(files) == 1 else "", g.today, by=g.user, pages=request.form.get("pages", ""))
                attached += 1
            except ValueError as exc:
                flash(str(exc), "error")
        if attached:
            flash(f"Attached {attached} file{'s' if attached > 1 else ''}")
        return redirect(_back(item=item_id, tab="files"))

    @app.post("/item/<item_id>/correct")
    def correct(item_id: str) -> Response:
        """Fix or delete a log entry, history event or enclosure, or change the origin."""
        f = request.form
        n = int(f["n"]) if f.get("n") else None
        _, what = actions.correct(store, item_id, f.get("what", ""), n, when=_form_date(f, "date"),
                                  text=f.get("text") or None, result=f.get("result") or None,
                                  until=_form_date(f, "until"), title=f.get("title") or None,
                                  pages=f.get("pages"),
                                  delete=bool(f.get("delete")), today=g.today, by=g.user)
        flash(what[:1].upper() + what[1:])
        return redirect(_back(item=item_id, tab=f.get("tab", "history")))

    @app.post("/item/<item_id>/schedule")
    def schedule(item_id: str) -> Response:
        """Save the Schedules editor: type, rules, notice, procedure and reference."""
        f = request.form
        when = _form_date(f, "effective") or g.today
        sched = _schedule_from(f)  # check the rules before changing anything
        item, old = actions.retype(store, item_id, f.get("type_code") or store.get(item_id).type_code,
                                   when, by=g.user)
        actions.reschedule(store, item.id, sched, when, by=g.user)
        if texts := {name: f[name] for name in ("procedure", "reference") if name in f}:
            actions.set_texts(store, item.id, texts, when, by=g.user)
        if "consumables" in f:
            actions.set_consumables(store, item.id, f["consumables"], when, by=g.user)
        flash(f"{item.id}: schedule saved" + (f" (was {old})" if old != item.id else ""))
        return redirect(url_for("schedules"))

    @app.post("/reports/<d>/notes")
    def notes(d: str) -> Response:
        """Save the upcoming report's notes box."""
        actions.set_notes(store, date.fromisoformat(d), request.form.get("notes", ""))
        flash("Notes saved")
        return redirect(url_for("reports", d=d))

    @app.post("/reports/<d>/issue")
    def issue(d: str) -> Response:
        """Issue the report: store its PDF and start the next period."""
        rec, warnings = actions.issue(store, date.fromisoformat(d), request.form.get("sheets") or None,
                                      request.form.get("enclosures") or None)
        for w in warnings:
            flash(w, "error")
        flash(f"Issued the {long(rec.date)} report")
        return redirect(url_for("reports", d=d))

    @app.post("/copy/push")
    def push_now() -> Response:
        """Copy on GitHub's Push now: start a push in the background and come back at once."""
        if pusher is None:
            abort(404)
        flash("Pushing\u2026 reload the page in a minute to see how it went" if pusher.push_soon()
              else "A push is already running")
        return redirect(_back())

    return app


# ---------------------------------------------------------------- helpers
def _stamp(iso: str | None) -> str:
    """'2026-12-10T03:00:12' -> '12/10/2026 at 03:00'."""
    return f"{datetime.fromisoformat(iso):%m/%d/%Y at %H:%M}" if iso else "never"

def _initials(name: str | None) -> str:
    """'Sam Lee' -> 'SL'."""
    return "".join(w[0] for w in (name or "").split()[:2]).upper() or "?"


def _matches(item: Item, q: str) -> bool:
    """Does the search text appear in the item's ID, title, texts or log?"""
    q = q.lower()
    texts = [item.id, item.title, *(getattr(item, n) for n in TEXT_FIELDS), *(e.entry for e in item.log)]
    return any(q in t.lower() for t in texts)


def _back(**params: Any) -> str:
    """The page the form came from, with `params` set or removed. The form's `next`
    field is a path inside the app; under ingress it needs the ingress prefix in
    front, or the browser leaves the add-on and loads Home Assistant inside itself."""
    nxt = request.form.get("next", "")
    if nxt.startswith("/") and not nxt.startswith("//"):  # a path in this app, nothing else
        target = request.script_root + nxt
    else:
        target = request.referrer or url_for("overview")
    path, _, query = target.partition("?")
    args = {k: v for k, v in parse_qsl(query) if k not in ("item", "tab", "new", "edit")}
    args.update({k: str(v) for k, v in params.items() if v})
    return path + ("?" + urlencode(args) if args else "")


def _form_date(form, name: str) -> date | None:
    """A date field, or None if it was left empty."""
    return parse_date(form[name]) if form.get(name, "").strip() else None


def _parts_from(form, when: date) -> dict[str, date | None]:
    """The Complete dialog's consumable rows: name -> day replaced, or None if
    skipped (rows left "Not replaced" are left out)."""
    out: dict[str, date | None] = {}
    rows = zip(form.getlist("part"), form.getlist("part_action"), form.getlist("part_date"))
    for name, action, day in rows:
        if action == "replaced":
            out[name] = parse_date(day) if day else when
        elif action == "skipped":
            out[name] = None
    return out


def _schedule_from(form) -> Schedule:
    """A schedule from the repeat fields shared by the New item and Schedules dialogs."""
    kind = form.get("kind", "seasonal")
    if kind == "as_needed":
        return AsNeeded()  # its form hides the notice field
    if kind == "seasonal":
        sched: Schedule = Seasonal(form.getlist("seasons"))
    elif kind == "interval":
        if not re.fullmatch(r"\d+", form.get("every", "").strip()):
            raise ValueError("Enter how often it repeats as a whole number")
        sched = Interval(int(form["every"]), form.get("unit", "days"), _form_date(form, "first_due"))
    elif kind == "annual":
        due = _form_date(form, "yearly_on")
        if due is None:
            raise ValueError("Choose the date it's due each year")
        sched = Annual(due.month, due.day)
    else:
        raise ValueError(f"Unknown repeat type {kind!r}")
    notice = form.get("notice", "").strip() or "0"
    if not notice.isdigit():
        raise ValueError("Enter the extra notice as a number of days")
    return sched.with_notice(int(notice))


def _panel(store: Store) -> dict[str, Any]:
    """Context for the item side panel, when ?item= is set."""
    item_id = request.args.get("item")
    if not item_id:
        return {"panel": None, "new": request.args.get("new")}
    item = store.get(item_id)
    others = [o for o in store.items() if o.id != item.id and o.id not in item.related]
    lead = store.lead
    s = replay(item, g.today, lead)
    start, end = window(store, store.next_report_date(g.today))
    due = {c["name"] for c in due_parts(item, s, s.round)} if item.part_seasons and s.round else set()
    return {"new": request.args.get("new"), "panel": {
        "item": item, "s": s, "pause": pause_at(item, g.today, lead),
        "due_parts": [c for c in item.consumables if c["name"] in due],
        "parts": [{**c, "due": c["name"] in due} for c in item.consumables] if item.part_seasons else [],
        "row": evaluate(item, start, end, lead),
        "next": upcoming(item, g.today, lead) if item.recurring else [],
        "log": list(enumerate(item.sorted_log(), 1))[::-1],
        "events": list(enumerate(item.numbered_events(), 1))[::-1],
        "fixes": [e for e in item.sorted_history() if e.event == "corrected"][::-1],
        "related": store.related(item),
        "link_choices": [(p, [o for o in others if o.prefix == p]) for p in CATEGORIES
                         if any(o.prefix == p for o in others)],
        "item_url": lambda other_id: _here(item=other_id, tab=None),
        "tab": request.args.get("tab", "log"),
        "close_url": _here(item=None, tab=None),
        "tab_url": lambda key: _here(tab=key),
    }}


def _here(**params: Any) -> str:
    """The current page's URL with `params` set (or removed, when None)."""
    args = {k: v for k, v in request.args.items() if k not in params}
    args.update({k: v for k, v in params.items() if v is not None})
    values: dict[str, Any] = {**(request.view_args or {}), **args}
    return url_for(request.endpoint or "", **values)


def describe_event(e) -> str:
    """One line for a history event in the item's History tab."""
    d = e.data
    if e.event in ("completed", "skipped"):
        parts = d.get("parts") or {}
        done = [f"{n} {short(parse_date(v))}" for n, v in parts.items() if v != "skipped"]
        skipped = [n for n, v in parts.items() if v == "skipped"]
        detail = "; ".join((["replaced " + ", ".join(done)] if done else [])
                           + (["skipped " + ", ".join(skipped)] if skipped else []))
        return (e.event.capitalize() + (f": {d['result']}" if d.get("result") else "")
                + (f" ({detail})" if detail else ""))
    if e.event == "replaced":
        return "Replaced " + ", ".join(d.get("parts", []))
    if e.event == "status":
        return f"Status: {CYCLE_STATUSES.get(d.get('status'), d.get('status'))}"
    if e.event == "delayed":
        return f"Delayed until {long(parse_date(d['until']))}" if d.get("until") else "Delayed"
    if e.event == "renamed":
        return f"Renamed (was \u201c{d.get('from', '')}\u201d)"
    if e.event == "updated":
        return f"Edited {TEXT_FIELDS.get(d.get('field'), d.get('field', 'item')).lower()}"
    if e.event == "rescheduled":
        try:
            old, new = Schedule.load(d["from"]).describe(), Schedule.load(d["to"]).describe()
            return f"Schedule changed from {old.lower()} to {new.lower()}"
        except (KeyError, ValueError):
            return "Schedule changed"
    if e.event == "imported":
        return f"Imported from the {e.date:%m/%d/%Y} summary ({d.get('evolution', '')})"
    if e.event == "created":
        return "Added to the tracker"
    if e.event == "renumbered":
        return f"Renumbered (was {d.get('from', '?')})"
    if e.event in ("linked", "unlinked"):
        return f"{'Linked to' if e.event == 'linked' else 'Unlinked from'} {d.get('item', '?')}"
    return e.event.capitalize()
