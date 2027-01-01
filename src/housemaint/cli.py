"""Command-line interface: `maint <command>`.

The data folder is ./data unless --data or HOUSEMAINT_DATA says otherwise.
Dates accept YYYY-MM-DD, MM/DD/YY or 'today'; the default is today.

Every command that changes data holds the folder's lock while it works and,
if the folder is a git repository, commits the change.
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import date
from pathlib import Path

from . import __version__, actions
from .actions import EVENT_VERBS
from .check import run_checks
from .dates import long, parse_date, short
from .engine import build_summary, defect_rows, replay
from .migrate import DATA_VERSION, migrate
from .model import CATEGORIES, SEVERITIES, TEXT_FIELDS, category_prefix
from .render import (
    ENCLOSURE_MODES,
    LatexError,
    build_defects,
    build_packet,
    compile_pdf,
    render_pdf,
)
from .schedule import Schedule, describe_days, parse_cli, parse_days
from .store import LockError, Store

# `maint set` field names -> Item attributes
FIELDS = {name.replace("_", "-"): name for name in TEXT_FIELDS}

EVENT_HELP = {
    "complete": "mark an item (or a P item's round) complete",
    "close": "close a defect (D item)",
    "cancel": "withdraw an item without completing it",
    "reopen": "undo the last complete, cancel or skip",
    "skip": "close a P item's current round without doing it",
    "defer": "take an item off the report until resumed (P items stop repeating)",
    "delay": "take an item (or a P item's round) off the report until a date",
    "resume": "end a deferral or delay now",
}
BY = os.environ.get("HOUSEMAINT_USER") or None  # who changes made here are recorded as


def _date(text: str | None) -> date:
    """Parse a date option; today if it wasn't given."""
    return parse_date(text) if text else date.today()


def _report_date(store: Store, text: str | None) -> date:
    """The report date given, or the next one on the cadence."""
    return _date(text) if text else store.next_report_date(date.today())


def _schedule(a: argparse.Namespace):
    """The schedule described by --seasons/--every/--annually/--as-needed/--first-due/--notice."""
    return parse_cli(a.seasons, a.every, a.annually,
                     parse_date(a.first_due) if a.first_due else None, a.notice, a.as_needed)


# ---------------------------------------------------------------- reading
def cmd_list(store: Store, a) -> int:
    """Print what a report will list, what's off the report, and the open defects."""
    d = _report_date(store, a.date)
    summary = build_summary(store, d)
    rows = {r.item.id: r for r in summary.rows()}
    print(f"Report {long(d)}  (changes after {short(summary.window_start)})")
    items = store.items()
    for prefix, cat in CATEGORIES.items():
        if not cat.biweekly:
            continue
        print(f"\n{cat.name}")
        for item in items:
            row = rows.get(item.id)
            if item.prefix != prefix or (row is None and not a.all):
                continue
            flag = "  OVERDUE" if row and row.overdue else ""
            print(f"  {item.id:<8}  {item.title:<36.36} {row.evolution if row else '(not listed)':<13} "
                  f"{item.last_cell}{flag}")
    if summary.paused:
        print("\nOff the report (deferred or delayed)")
        for item, p in summary.paused:
            when = f"until {long(p.until)}" if p.until else "until resumed"
            print(f"  {item.id:<8}  {item.title:<36.36} {p.kind} {short(p.since)}, {when}")
    if defects := defect_rows(store, date.today()):
        print("\nOpen defects (not on the report; `maint defects` prints them)")
        for r in defects:
            print(f"  {r.item.id:<8}  {r.item.title:<36.36} {SEVERITIES[r.item.severity]:<13} {r.item.source}".rstrip())
    return 0


def cmd_show(store: Store, a) -> int:
    """Print one item in full, numbering what `maint correct` can change."""
    item = store.get(a.id)
    s = replay(item, date.today(), store.lead)
    pause = s.active_pause
    print(f"{item.id}  {item.title}  ({item.category.name})")
    if item.origin:
        print(f"Origin: {long(item.origin)}")
    if item.defect:
        print(f"Severity: {SEVERITIES[item.severity]}" + (f"   Source: {item.source}" if item.source else ""))
    if s.closed:
        print(f"{item.closed_word(s.closed[0])}: {long(s.closed[1])}")
    if pause:
        print(f"Off the report: {pause.kind} on {short(pause.since)}"
              + (f" until {long(pause.until)}" if pause.until else " until resumed"))
    if item.recurring:
        print(f"Type: {store.config()['ongoing_types'].get(item.type_code, item.type_code)}")
        print(f"Schedule: {item.task_schedule.describe()}")
        if s.round and not (pause and pause.kind == "deferred"):
            ends = "open until done" if s.round.open_ended else f"overdue after {short(s.round.deadline)}"
            print(f"Next round: {s.round.label} (listed from {short(s.round.opens)}, {ends})")
        elif not s.closed and not pause:
            print("Next round: none open; set its status when it's needed")
        if s.done:
            print("Past rounds:")
            for p in s.done:
                text = f"skipped{': ' + p.result if p.result else ''}" if p.skipped else p.result
                print(f"  {p.label:<22} {short(p.closed)}  {text}".rstrip())
    print("\nLog:  (numbers are for `maint correct ID log N`)")
    for n, e in enumerate(item.sorted_log(), 1):
        print(f"  {n:>2}. {short(e.date)}  {e.entry}")
    if item.consumables:
        print("Consumables: " + "; ".join(item.consumables_text.splitlines()))
    for other in store.related(item):
        print(f"Related: {other.id}  {other.title}")
    for name, label in TEXT_FIELDS.items():
        if (text := getattr(item, name)).strip():
            print(f"\n{label}:\n" + "\n".join("  " + l for l in text.splitlines()))
    if item.enclosures:
        print("\nEnclosures:  (`maint correct ID enclosure N`)")
        for n, enc in enumerate(item.enclosures, 1):
            print(f"  {n:>2}. {enc.title}  [{enc.file}]  {short(enc.added)}"
                  + (f"  (prints: {enc.pages})" if enc.pages else ""))
    if events := item.numbered_events():
        print("\nHistory:  (`maint correct ID event N`)")
        for n, ev in enumerate(events, 1):
            extra = " ".join(f"{k}={v}" for k, v in ev.data.items())
            print(f"  {n:>2}. {short(ev.date)}  {ev.event} {extra}".rstrip())
    if fixes := [e for e in item.sorted_history() if e.event == "corrected"]:
        print("\nCorrections:")
        for ev in fixes:
            print(f"      {short(ev.date)}  {ev.data.get('what', '')}")
    return 0


def cmd_check(store: Store, a) -> int:
    """Validate the data folder; exit 1 if there are errors."""
    problems = run_checks(store, compile_test=a.compile)
    for p in problems:
        print(p)
    errors = sum(p.level == "error" for p in problems)
    print(f"{errors} error(s), {len(problems) - errors} warning(s)" if problems else "All files look good.")
    return 1 if errors else 0


# ---------------------------------------------------------------- changing
def cmd_init(store: Store, a) -> int:
    """Create the data folder."""
    store.init(git=a.git)
    print(f"Data folder ready at {store.root.resolve()}"
          + (" (versioned with git)" if store.is_git_repo() else ""))
    return 0


def cmd_new(store: Store, a) -> int:
    """Create an item with the next free ID."""
    recurring = category_prefix(a.category) == "P"
    if not recurring and (a.seasons or a.every or a.annually or a.as_needed or a.notice):
        raise ValueError("Only ongoing (P) items take a schedule")
    item = actions.create_item(store, a.category, a.title, _date(a.origin),
                               _schedule(a) if recurring else None,
                               parse_date(a.last_done) if a.last_done else None, a.log or "",
                               by=BY, type_code=a.type or "", severity=a.severity or "",
                               source=a.source or "")
    print(f"Created {item.id}: {item.title}")
    return 0


def cmd_defect(store: Store, a) -> int:
    """Change a defect's severity or source."""
    item = store.get(a.id)
    changes = {"severity": a.severity or item.severity, "source": item.source if a.source is None else a.source}
    item, _ = actions.edit_item(store, item.id, changes, _date(a.date), by=BY)
    print(f"{item.id}: {SEVERITIES[item.severity]}" + (f", source: {item.source}" if item.source else ""))
    return 0


def cmd_reschedule(store: Store, a) -> int:
    """Change a P item's schedule from --date on, keeping its notice unless --notice is given."""
    old, new = store.get(a.id).task_schedule, _schedule(a)
    if a.notice is None and new.kind != "as_needed":  # as needed has no notice
        new.with_notice(old.notice)
    item, _ = actions.edit_item(store, a.id, {"schedule": new}, _date(a.date), by=BY)
    print(f"{item.id}: schedule is now {item.task_schedule.describe()}")
    return 0


def cmd_retype(store: Store, a) -> int:
    """Move an ongoing task to another type (it gets a new ID; the old one still works)."""
    item, old = actions.edit_item(store, a.id, {"type_code": a.type}, _date(a.date), by=BY)
    print(f"{old} is now {item.id}" if old != item.id else f"{item.id}: type unchanged")
    return 0


def cmd_consumables(store: Store, a) -> int:
    """Set what an ongoing task replaces each time ("Name: part"; none clears them)."""
    item, _ = actions.edit_item(store, a.id, {"consumables": "\n".join(a.lines)}, _date(a.date), by=BY)
    print(f"{item.id}: " + ("; ".join(item.consumables_text.splitlines()) or "no consumables"))
    return 0


def cmd_link(store: Store, a) -> int:
    """Link two items as related, or unlink them."""
    first, second = actions.link(store, a.id, a.other, _date(a.date), by=BY, remove=a.command == "unlink")
    print(f"{first.id} and {second.id} " + ("are no longer linked" if a.command == "unlink" else "are linked"))
    return 0


def cmd_notice(store: Store, a) -> int:
    """Set how early a P item is listed."""
    days = parse_days(a.notice)
    schedule = Schedule.load(store.get(a.id).task_schedule.to_dict()).with_notice(days)
    item, _ = actions.edit_item(store, a.id, {"schedule": schedule}, _date(a.date), by=BY)
    print(f"{item.id}: " + (f"listed {describe_days(days)} early" if days else "normal notice"))
    return 0


def cmd_log(store: Store, a) -> int:
    """Add a log entry."""
    when = _date(a.date)
    item = actions.add_log(store, a.id, a.text, when, by=BY)
    print(f"{item.id}: logged {short(when)}  {a.text}")
    return 0


def cmd_status(store: Store, a) -> int:
    """Set the status of a P item's current round."""
    item = actions.set_status(store, a.id, a.status, _date(a.date), by=BY)
    print(f"{item.id}: status set to {a.status}")
    return 0


def cmd_event(store: Store, a) -> int:
    """complete, cancel, reopen, skip, defer, delay or resume."""
    when = _date(a.date)
    until = parse_date(a.until) if a.command == "delay" else None
    parts = None
    if getattr(a, "part", None):
        parts = {}
        for spec in a.part:
            name, _, day = spec.rpartition("=")
            if not name.strip():
                raise ValueError(f"--part needs NAME=DATE or NAME=skipped, got {spec!r}")
            parts[name.strip()] = None if day.strip().lower() == "skipped" else parse_date(day)
    item = actions.record_event(store, a.id, a.command, when, a.log or "", until, by=BY, parts=parts)
    detail = f" until {long(until)}" if until else ""
    if a.command == "defer":
        detail = f"; off the report until `maint resume {item.id}`"
    print(f"{item.id}: {EVENT_VERBS[a.command]} {short(when)}{detail}")
    return 0


def cmd_replaced(store: Store, a) -> int:
    """Record consumables replaced between rounds."""
    when = _date(a.date)
    item = actions.record_replacement(store, a.id, a.parts, when, a.log or "", by=BY)
    print(f"{item.id}: replaced {', '.join(a.parts)} {short(when)}")
    return 0


def cmd_correct(store: Store, a) -> int:
    """Fix or delete a log entry, history event, enclosure, or the origin date."""
    item, what = actions.correct(
        store, a.id, a.what, a.n, when=parse_date(a.date) if a.date else None, text=a.text,
        result=a.result, until=parse_date(a.until) if a.until else None, title=a.title,
        pages=a.pages, delete=a.delete, by=BY)
    print(f"{item.id}: {what}")
    return 0


def cmd_rename(store: Store, a) -> int:
    """Change an item's title (shows as Renamed)."""
    old = store.get(a.id).title
    item, _ = actions.edit_item(store, a.id, {"title": a.title}, _date(a.date), by=BY)
    print(f"{item.id}: '{old}' -> '{item.title}'")
    return 0


def cmd_set(store: Store, a) -> int:
    """Replace comments, next steps, procedure or reference."""
    if a.file:
        text = Path(a.file).read_text(encoding="utf-8")
    else:
        text = sys.stdin.read() if a.text == "-" else (a.text or "")
    item, _ = actions.edit_item(store, a.id, {FIELDS[a.field]: text}, _date(a.date), by=BY)
    print(f"{item.id}: {a.field} updated")
    return 0


def cmd_enclose(store: Store, a) -> int:
    """Attach a file to an item."""
    path = Path(a.file)
    item, enc = actions.enclose(store, a.id, path.name, path.read_bytes(), a.title or path.stem,
                                _date(a.date), by=BY, pages=a.pages)
    print(f"{item.id}: enclosed {enc.file}")
    return 0


def cmd_note(store: Store, a) -> int:
    """Add a line to a report's Notes and Comments box."""
    d = _report_date(store, a.report)
    actions.add_note(store, d, a.text)
    print(f"Note added to the {long(d)} report")
    return 0


# ---------------------------------------------------------------- reports
def _stop_on_errors(store: Store) -> bool:
    """Print `check` errors to stderr; True if there were any."""
    errors = [p for p in run_checks(store) if p.level == "error"]
    for p in errors:
        print(p, file=sys.stderr)
    if errors:
        print("Fix these (see `maint check`) before building a report.", file=sys.stderr)
    return bool(errors)


def _warn(warnings: list[str]) -> None:
    """Print report warnings to stderr."""
    for w in warnings:
        print(f"warning: {w}", file=sys.stderr)


def cmd_report(store: Store, a) -> int:
    """Render a report (PDF or .tex) without recording it."""
    d = _report_date(store, a.date)
    if _stop_on_errors(store):
        return 1
    out = Path(a.out or f"maintenance-{d.isoformat()}.{'tex' if a.tex else 'pdf'}")
    if a.tex:
        out.write_text(build_packet(store, d, a.sheets, a.enclosures).source, encoding="utf-8")
    else:
        pdf, warnings = render_pdf(store, d, a.sheets, a.enclosures)
        _warn(warnings)
        out.write_bytes(pdf)
    print(f"Wrote {out}")
    return 0


def cmd_defects(store: Store, a) -> int:
    """Print the Defects report (PDF or .tex): every open defect, then each one's sheet."""
    today = date.today()
    packet = build_defects(store, today, a.all, a.enclosures)
    out = Path(a.out or f"defects-{today.isoformat()}.{'tex' if a.tex else 'pdf'}")
    if a.tex:
        out.write_text(packet.source, encoding="utf-8")
    else:
        out.write_bytes(compile_pdf(packet.source, packet.attachments))
    print(f"Wrote {out}")
    return 0


def cmd_issue(store: Store, a) -> int:
    """Render a report, store its PDF and record it as issued."""
    d = _report_date(store, a.date)
    if _stop_on_errors(store):
        return 1
    rec, warnings = actions.issue(store, d, a.sheets, a.enclosures, a.force)
    _warn(warnings)
    print(f"Issued {long(d)} report: {store.reports_dir / (rec.pdf or '')}")
    return 0


def cmd_serve(store: Store, a) -> int:
    """Run the web page (for trying it out; the add-on runs it behind Home Assistant)."""
    from .web import create_app  # Flask is only needed for this command
    create_app(store.root).run(host=a.host, port=a.port, debug=False)
    return 0


def cmd_backup(store: Store, a) -> int:
    """Commit anything outstanding and push the history to its remote."""
    with store.lock():
        store.commit("Backup")
        target = store.backup()
    print(f"Pushed history to {target}")
    return 0


# ---------------------------------------------------------------- parser
def _flag(help_: str) -> dict:
    """Keyword arguments for an on/off option."""
    return {"action": "store_true", "help": help_}


def build_parser() -> argparse.ArgumentParser:
    """The `maint` argument parser. Each subcommand lists its arguments as
    names or (name, add_argument keyword arguments) pairs."""
    p = argparse.ArgumentParser(prog="maint", description="House maintenance tracker")
    p.add_argument("--data", default=os.environ.get("HOUSEMAINT_DATA", "data"),
                   help="data folder (default ./data or $HOUSEMAINT_DATA)")
    p.add_argument("--version", action="version", version=f"housemaint {__version__} (data format {DATA_VERSION})")
    sub = p.add_subparsers(dest="command", required=True)

    def add(name: str, func, help_: str, *specs, schedule: bool = False) -> None:
        """Add a subcommand with its arguments."""
        sp = sub.add_parser(name, help=help_, description=help_)
        sp.set_defaults(func=func)
        for spec in specs:
            flag, kw = (spec, {}) if isinstance(spec, str) else spec
            sp.add_argument(flag, **kw)
        if schedule:
            g = sp.add_argument_group("schedule (P items, choose one)")
            g.add_argument("--seasons", help="e.g. Fa,Sp or Fa/Sp (seasons start on the 21st)")
            g.add_argument("--every", help="e.g. 90d, 2w, 3mo, 1y after the last completion")
            g.add_argument("--annually", metavar="MM/DD", help="due every year on this date")
            g.add_argument("--as-needed", action="store_true",
                           help="no calendar: listed from when you set its status until it's done")
            g.add_argument("--first-due", help="with --every: when the first round is due (default: now)")
            g.add_argument("--notice", help="list it this much earlier than usual, e.g. 4w or 21d")

    when = ("--date", {"help": "when (default today)"})
    report_date = ("--date", {"help": "report date (default: next on the cadence)"})
    log = ("--log", {"help": "also add this log entry (for a P round, also its result or the reason)"})
    report_opts = (report_date,
                   ("--sheets", {"choices": ["all", "changed", "none"],
                                 "help": "which item sheets to include (default from config)"}),
                   ("--enclosures", {"choices": list(ENCLOSURE_MODES),
                                     "help": "which enclosures to print behind the sheets: new (added "
                                             "during the period), all or none (default from config)"}))

    add("init", cmd_init, "create an empty data folder", ("--git", _flag("also version it with git")))
    add("check", cmd_check, "validate every file in the data folder",
        ("--compile", _flag("also build the next report's PDF")))
    add("list", cmd_list, "show what the next report will list",
        report_date, ("--all", _flag("include items not on the report")))
    add("show", cmd_show, "show one item in full", "id")
    add("new", cmd_new, "create an item with the next free ID",
        ("category", {"help": "R/corrective, Q/proactive, P/ongoing or D/defect"}), "title",
        ("--origin", {"help": "origin date (default today)"}),
        ("--log", {"help": 'first log entry, dated the origin (R/Q/D items: "Item created" if not given)'}),
        ("--severity", {"choices": list(SEVERITIES), "help": "D items (required): how serious it is"}),
        ("--source", {"help": 'D items: how it was found, e.g. "Home inspection 05/2026"'}),
        ("--last-done", {"help": "P items: when it was last done, if before tracking started"}),
        ("--type", {"help": "P items: the type, e.g. HVAC (see config.json's ongoing_types)"}),
        schedule=True)
    add("consumables", cmd_consumables, "set what a P item replaces each time (reported to Home Assistant)",
        "id", ("lines", {"nargs": "*", "help": 'e.g. "Furnace filter: 16x25x1 MERV 8", or "Water panel: #12 @ Fall" '
                                               "for a part due only in some seasons, or \"Bulb: G9 40 W @ if needed\"; none clears them"}), when)
    add("defect", cmd_defect, "change a defect's severity or source",
        "id", ("--severity", {"choices": list(SEVERITIES)}), ("--source", {"help": "new source (\"\" clears it)"}),
        when)
    add("retype", cmd_retype, "move a P item to another type; it gets a new ID",
        "id", ("type", {"help": "e.g. PLMB"}), when)
    add("link", cmd_link, "link two related items (each lists the other)",
        "id", ("other", {"help": "the item to link it to"}), when)
    add("unlink", cmd_link, "remove the link between two items",
        "id", ("other", {"help": "the item it's linked to"}), when)
    add("reschedule", cmd_reschedule, "change a P item's schedule from today (or --date) on",
        "id", when, schedule=True)
    add("notice", cmd_notice, "list a P item earlier than usual (0 for normal notice)",
        "id", ("notice", {"help": "e.g. 4w, 21d, 1mo or 0"}), when)
    add("log", cmd_log, "add a log entry", "id", "text", when)
    add("status", cmd_status, "set the current round's status (P items)",
        "id", ("status", {"help": "scheduling or in-progress"}), when)
    for name, help_ in EVENT_HELP.items():
        until = [("--until", {"required": True, "help": "date it comes back"})] if name == "delay" else []
        part = [("--part", {"action": "append", "metavar": "NAME=DATE",
                            "help": "a consumable replaced on DATE (or NAME=skipped); repeat for each "
                                    "(default: every part due this round, replaced on the completion date)"})] \
            if name == "complete" else []
        add(name, cmd_event, help_, "id", *until, *part, when, log)
    add("replaced", cmd_replaced, "record consumables replaced between rounds (doesn't complete the round)",
        "id", ("parts", {"nargs": "+", "help": "consumable names"}), when, log)
    add("correct", cmd_correct, "fix or delete a log entry, history event, origin or enclosure",
        "id", ("what", {"choices": ["log", "event", "origin", "enclosure"]}),
        ("n", {"nargs": "?", "type": int, "help": "entry number, as shown by `maint show`"}),
        ("--date", {"help": "new date"}), ("--text", {"help": "new log text"}),
        ("--result", {"help": "new result (completed/skipped events)"}),
        ("--until", {"help": "new date for a delay"}), ("--title", {"help": "new enclosure title"}),
        ("--pages", {"help": "enclosure pages to print: all, none or a range such as 1-24"}),
        ("--delete", _flag("remove it")))
    add("rename", cmd_rename, "change an item's title", "id", "title", when)
    add("set", cmd_set, "replace an item's comments, next steps, procedure or reference",
        "id", ("field", {"choices": list(FIELDS)}),
        ("text", {"nargs": "?", "help": "new text, or - to read stdin"}),
        ("--file", {"help": "read the text from a file"}), when)
    add("enclose", cmd_enclose, "attach a file (permit, receipt, photo) to an item",
        "id", "file", "--title",
        ("--pages", {"default": "", "help": "pages to print: all (default), none (keep on file) or a range such as 1-24"}),
        when)
    add("note", cmd_note, "add a line to a report's Notes and Comments box",
        ("text", {"help": "start with two spaces and '- ' for a sub-bullet"}),
        ("--report", {"help": "report date (default: next on the cadence)"}))
    add("report", cmd_report, "render a report without recording it", *report_opts,
        ("--out", {"help": "output file"}), ("--tex", _flag("write the .tex source instead of a PDF")))
    add("defects", cmd_defects, "print the Defects report: every open defect, most serious first, "
        "then each one's sheet (not stored)",
        ("--all", _flag("include closed defects")),
        ("--enclosures", {"choices": ["none", "all"], "default": "none",
                          "help": "print each defect's enclosures behind its sheet (default none)"}),
        ("--out", {"help": "output file"}), ("--tex", _flag("write the .tex source instead of a PDF")))
    add("issue", cmd_issue, "render and record a report; it becomes the baseline for the next one",
        *report_opts, ("--force", _flag("re-issue a report")))
    add("serve", cmd_serve, "run the web page", ("--host", {"default": "127.0.0.1"}),
        ("--port", {"type": int, "default": 8099}))
    add("backup", cmd_backup, "push the data folder's git history to its remote")
    return p


def main(argv: list[str] | None = None) -> int:
    """Entry point for the `maint` command."""
    args = build_parser().parse_args(argv)
    try:
        store = Store(args.data)
        if args.func not in (cmd_init, cmd_check):  # check reports the format instead
            for line in migrate(store):  # an update may have changed the data format
                print(line, file=sys.stderr)
        return args.func(store, args)
    except (KeyError, ValueError, LatexError, LockError, RuntimeError, OSError) as exc:
        msg = exc.args[0] if isinstance(exc, KeyError) and exc.args else str(exc)
        print(f"error: {msg}", file=sys.stderr)
        return 1
