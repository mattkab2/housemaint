"""Render the biweekly packet (summary page(s) + item sheets) to LaTeX and PDF.

Only a small set of LaTeX packages is used, all from TeX Live's base,
"latex-recommended" and "fonts-recommended" sets: geometry, fontenc,
mathptmx, helvet, xcolor (+colortbl), array, tabularx, longtable, pdflscape
and pdfpages.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import jinja2

from .dates import long, short
from .engine import PastRound, Row, Summary, build_summary, season_checklist
from .latex import rich, tex
from .layout import TableRow, paginate
from .store import Store

PRINTABLE = {".pdf": "pdf", ".png": "image", ".jpg": "image", ".jpeg": "image"}
TEMPLATES = Path(__file__).parent / "templates"
QRCODE_STY = TEMPLATES / "qrcode.sty"  # LaTeX package shipped along, so no TeX install needs it
_STEP_PREFIX = re.compile(r"^\s*(?:[-*•]|\[\s?\]|\d+[.)])\s*")


class LatexError(RuntimeError):
    """pdflatex is missing or failed."""


@dataclass
class Attachment:
    """An enclosure printed behind its item's sheet."""
    name: str      # file name inside the LaTeX work folder
    source: Path
    kind: str      # "pdf" or "image"


@dataclass
class Packet:
    """LaTeX source plus the enclosure files it includes."""
    source: str
    attachments: list[Attachment] = field(default_factory=list)


def _template() -> jinja2.Template:
    """packet.tex, with Jinja delimiters that don't clash with LaTeX braces."""
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(TEMPLATES),
        block_start_string="<%", block_end_string="%>",
        variable_start_string="<<", variable_end_string=">>",
        comment_start_string="<#", comment_end_string="#>",
        trim_blocks=True, lstrip_blocks=True,
        autoescape=False, undefined=jinja2.StrictUndefined,
    )
    return env.get_template("packet.tex")


def _summary_cells(row: Row) -> list[str]:
    """The four summary-table cells for a row; overdue rows are bold."""
    cells = [f"\\mbox{{{row.item.id}}}", tex(row.item.title), tex(row.evolution), tex(row.item.last_cell)]
    return [f"\\textbf{{{c}}}" for c in cells] if row.overdue else cells


def _procedure_steps(text: str) -> list[str]:
    """One step per non-blank line; leading bullets, [ ] or numbers are dropped."""
    return [tex(_STEP_PREFIX.sub("", line).strip()) for line in text.splitlines() if line.strip()]


def _sheet_meta(row: Row) -> str:
    """The line under the sheet header: schedule and round, closing date, pause."""
    item, parts = row.item, []
    if item.recurring:
        parts.append(f"\\textbf{{Schedule:}} {tex(item.schedule.describe())}")
        if row.round:
            parts.append(f"\\textbf{{Round:}} {tex(row.round.label)}")
        status = tex(row.evolution)
        if row.overdue and row.round:
            status = (status if row.evolution == "Overdue" else f"{status}, overdue") \
                + f" since {short(row.round.deadline)}"
        parts.append(f"\\textbf{{Status:}} {status}")
    elif row.closed_on:
        parts.append(f"\\textbf{{{tex(row.evolution)}:}} {long(row.closed_on)}")
    if row.pause and row.pause.kind == "delayed":
        parts.append(f"\\textbf{{Delayed}} on {short(row.pause.since)} until {long(row.pause.until)}; "
                     "off the report until then")
    elif row.pause:
        parts.append(f"\\textbf{{Deferred}} on {short(row.pause.since)}; off the report until resumed")
    return "\\qquad ".join(parts)


def _outcome(p: PastRound) -> str:
    """The Result cell of the past-rounds table."""
    if p.skipped:
        return "\\textit{Skipped}" + (f": {tex(p.result)}" if p.result else "")
    return tex(p.result)


def _shaded(rows: list[list[str] | None]) -> list[TableRow]:
    """Sheet table rows, shading every second one."""
    return [TableRow(cells, i % 2 == 1) for i, cells in enumerate(rows)]


def _qr_text(link: str | None, item_id: str) -> str:
    """The QR code's link for an item (`{id}` filled in), escaped for the qrcode package."""
    if not link:
        return ""
    return re.sub(r"([\\#$&^_~%{}])", r"\\\1", link.replace("{id}", item_id))


def _sheet(row: Row, store: Store, cfg: dict, window: tuple[date, date],
           attach: bool) -> tuple[dict, list[Attachment]]:
    """Template context for one item's sheet, and the enclosures to print behind it.
    Log entries and enclosures dated after the report don't appear, so a report
    made late (a forgotten one) shows the log as it stood; the text sections
    (comments, next steps, ...) are printed as they are now."""
    item = row.item
    start, end = window
    entries = [e for e in item.sorted_log() if e.date <= end]
    earlier = 0
    if row.log_since is not None:
        earlier = sum(1 for e in entries if e.date <= row.log_since)
        entries = [e for e in entries if e.date > row.log_since]
    keep = int(cfg.get("sheet_past_rounds", 6))
    past = row.past_rounds[-keep:] if keep > 0 else []

    enclosures, attachments = [], []
    for n, e in enumerate(item.enclosures, 1):
        if e.added and e.added > end:
            continue
        path = store.enclosures_dir / e.file
        kind = PRINTABLE.get(path.suffix.lower())
        printed = bool(attach and kind and e.added and start < e.added <= end and path.exists())
        if printed:
            attachments.append(Attachment(f"enc-{item.id}-{n}{path.suffix.lower()}", path, kind))
        enclosures.append({"title": tex(e.title), "file": tex(Path(e.file).name),
                           "added": short(e.added), "printed": printed})

    return {
        "id": item.id,
        "label": f"sheetend:{item.id}",
        "title": tex(item.title),
        "origin": long(item.origin),
        "meta": _sheet_meta(row),
        "related": "; ".join(f"\\textbf{{{o.id}}} {tex(o.title)}" for o in store.related(item)),
        "qr": _qr_text(cfg.get("qr_link"), item.id),
        "log": _shaded([[short(e.date), tex(e.entry)] for e in entries] or [None] * 3),
        "earlier": earlier,
        "past": _shaded([[tex(p.label), short(p.closed), _outcome(p)] for p in past]),
        "past_hidden": len(row.past_rounds) - len(past),
        "comments": rich(item.comments),
        "next_steps": rich(item.next_steps),
        "procedure": _procedure_steps(item.procedure),
        "reference": rich(item.reference),
        "consumables": [tex(c["name"]) + (f" \\textendash\\ {tex(c['part'])}" if c.get("part") else "")
                        for c in item.consumables],
        "enclosures": enclosures,
        "attachments": [{"name": a.name, "kind": a.kind} for a in attachments],
    }, attachments


def select_sheets(summary: Summary, mode: str) -> list[Row]:
    """The rows that get a sheet: "all", "changed" (not No Change) or "none"."""
    if mode not in ("all", "changed", "none"):
        raise ValueError(f"sheets must be all, changed or none (got {mode!r})")
    return [r for r in summary.rows() if mode == "all" or (mode == "changed" and r.changed)]


def build_packet(store: Store, d: date, sheets: str | None = None,
                 enclosures: bool | None = None, summary: Summary | None = None) -> Packet:
    """The LaTeX for the report dated `d`. `sheets` and `enclosures` default to config."""
    cfg = store.config()
    summary = summary or build_summary(store, d)
    attach = cfg.get("print_new_enclosures", True) if enclosures is None else enclosures
    cells = {p: [_summary_cells(r) for r in sec.rows] for p, sec in summary.sections.items()}

    sheet_ctx, attachments = [], []
    for row in select_sheets(summary, sheets or cfg["sheets"]):
        ctx, att = _sheet(row, store, cfg, (summary.window_start, summary.date), attach)
        sheet_ctx.append(ctx)
        attachments += att

    source = _template().render(
        title=f"Biweekly Maintenance Record {long(d)}",
        qr=any(s["qr"] for s in sheet_ctx),
        checklist=None,
        footer=f"Report {long(d)}",
        date=long(d),
        pages=paginate(summary.sections, cells),
        any_overdue=any(r.overdue for r in summary.sections["P"].rows),
        notes=rich(summary.notes),
        sheets=sheet_ctx,
    )
    return Packet(source, attachments)


def build_checklist(store: Store, season: str, today: date) -> Packet:
    """The seasonal checklist's LaTeX: a cover listing every scheduled ongoing
    task due in the next `season` (the current one if we're in it), then a sheet
    for each listing. Nothing is stored; it's a paper aid."""
    cfg = store.config()
    occ, rows = season_checklist(store, season, today)
    sheets = []
    for n, row in enumerate(rows, 1):
        ctx, _ = _sheet(row, store, cfg, (today, today), attach=False)
        ctx["label"] = f"sheetend:{row.item.id}:{n}"  # a task due twice gets two sheets
        sheets.append(ctx)
    cells = [["\\tickbox", f"\\mbox{{{r.item.id}}}", tex(r.item.title), tex(r.evolution), "", ""] for r in rows]
    source = _template().render(
        title=f"Seasonal Maintenance Checklist {occ.label}", date=long(today), pages=[], any_overdue=False,
        notes="", sheets=sheets, qr=any(s["qr"] for s in sheets), footer=f"{tex(occ.label)} checklist",
        checklist={"season": tex(occ.label), "dates": f"{long(occ.start)} -- {long(occ.end)}",
                   "rows": _shaded(cells + [None] * 3), "rows_filled": bool(rows)},
    )
    return Packet(source)


def render_pdf(store: Store, d: date, sheets: str | None = None, enclosures: bool | None = None,
               summary: Summary | None = None) -> tuple[bytes, list[str]]:
    """Returns (pdf, warnings). If an enclosure breaks the build, the packet
    is rebuilt without enclosures and a warning names them."""
    packet = build_packet(store, d, sheets, enclosures, summary)
    try:
        return compile_pdf(packet.source, packet.attachments), []
    except LatexError as exc:
        if not packet.attachments:
            raise
        pdf = compile_pdf(build_packet(store, d, sheets, False, summary).source)
        names = ", ".join(f"{a.source.parent.name}/{a.source.name}" for a in packet.attachments)
        cause = next((l for l in str(exc).splitlines() if l.startswith("!")), "")
        return pdf, [f"Enclosures were left out because LaTeX couldn't include them ({names}). {cause}".strip()]


def compile_pdf(source: str, attachments: list[Attachment] | None = None,
                engine: str = "pdflatex") -> bytes:
    """Compile LaTeX in a temporary folder, re-running while LaTeX asks
    (for "Page x of y"), and return the PDF."""
    exe = shutil.which(engine)
    if not exe:
        raise LatexError(f"{engine} was not found. Install a TeX distribution (TeX Live or MiKTeX), "
                         "or use --tex to write the .tex file only.")
    with tempfile.TemporaryDirectory(prefix="housemaint-") as tmp:
        work = Path(tmp)
        (work / "report.tex").write_text(source, encoding="utf-8")
        shutil.copyfile(QRCODE_STY, work / QRCODE_STY.name)
        for a in attachments or []:
            shutil.copyfile(a.source, work / a.name)
        for _ in range(3):
            proc = subprocess.run([exe, "-interaction=nonstopmode", "-halt-on-error", "report.tex"],
                                  cwd=work, capture_output=True, text=True, errors="replace", timeout=300)
            log_path = work / "report.log"
            log = log_path.read_text(errors="replace") if log_path.exists() else proc.stdout
            if proc.returncode != 0 or not (work / "report.pdf").exists():
                lines = log.splitlines()
                first = next((i for i, l in enumerate(lines) if l.startswith("!")), None)
                raise LatexError("LaTeX failed:\n" + "\n".join(
                    lines[first:first + 8] if first is not None else lines[-20:]))
            if "Rerun to get" not in log and "Rerun LaTeX" not in log:
                break
        return (work / "report.pdf").read_bytes()
