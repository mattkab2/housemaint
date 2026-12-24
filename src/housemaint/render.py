"""Render the biweekly packet (summary page(s) + item sheets), the seasonal
checklist and the Defects report to LaTeX and PDF.

Only a small set of LaTeX packages is used, all from TeX Live's base,
"latex-recommended" and "fonts-recommended" sets: geometry, fontenc,
mathptmx, helvet, xcolor (+colortbl), array, tabularx, longtable, pdflscape
and pdfpages. Markdown enclosures are the exception: each is built on its own
with LuaLaTeX and the markdown package (TeX Live's "luatex" and "latex-extra").
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import jinja2

from .dates import long, short
from .engine import (
    PastRound,
    Row,
    Summary,
    build_summary,
    closing_note,
    defect_rows,
    season_checklist,
)
from .latex import rich, tex
from .layout import TableRow, paginate
from .model import SEVERITIES
from .store import Store

# Enclosures that can be printed. Markdown is rendered to a PDF first (see _markdown_pdf).
PRINTABLE = {".pdf": "pdf", ".png": "image", ".jpg": "image", ".jpeg": "image",
             ".md": "markdown", ".markdown": "markdown"}
# Which enclosures print behind their sheet: those added during the period, all of them, or none.
ENCLOSURE_MODES = ("new", "all", "none")
TEMPLATES = Path(__file__).parent / "templates"
QRCODE_STY = TEMPLATES / "qrcode.sty"  # LaTeX package shipped along, so no TeX install needs it
_STEP_PREFIX = re.compile(r"^\s*(?:[-*•]|\[\s?\]|\d+[.)])\s*")


class LatexError(RuntimeError):
    """pdflatex (or lualatex, for Markdown) is missing or failed."""


def pdf_problem(name: str, data: bytes) -> str | None:
    """Why LaTeX can't include the file `name`, or None if it can (or isn't a PDF by name)."""
    if PRINTABLE.get(Path(name).suffix.lower()) != "pdf":
        return None
    if not data.startswith(b"%PDF"):
        return "is not a valid PDF"
    return "is password-protected or encrypted" if b"/Encrypt" in data else None


def check_pages(name: str, data: bytes, pages: str) -> None:
    """Refuse a range (as normalize_pages returns it) for anything but a PDF, or
    past its last page, which would stop the packet from building. Without
    pdflatex the pages can't be counted, so only the kind of file is checked."""
    if pages in ("", "none"):
        return
    if PRINTABLE.get(Path(name).suffix.lower()) != "pdf":
        raise ValueError(f"{name} is not a PDF, so the pages to print can only be all or none")
    if not shutil.which("pdflatex"):
        return
    with tempfile.TemporaryDirectory(prefix="housemaint-") as tmp:
        work = Path(tmp)
        (work / "enclosure.pdf").write_bytes(data)
        try:
            _run_latex("pdflatex", work, "count", "\\documentclass{article}\\begin{document}\\pdfximage{enclosure.pdf}"
                       "\\typeout{PAGES=\\the\\pdflastximagepages}x\\end{document}")
        except LatexError as exc:
            raise ValueError(f"{name} can't be read as a PDF, so its pages can't be chosen") from exc
        found = re.search(r"^PAGES=(\d+)", (work / "count.log").read_text(errors="replace"), re.MULTILINE)
    count = int(found[1]) if found else 0
    if max(int(n) for n in re.findall(r"\d+", pages)) > count:
        raise ValueError(f"{name} has {count} page{'' if count == 1 else 's'}, so it can't print {pages}")


@dataclass
class Attachment:
    """An enclosure printed behind its item's sheet."""
    name: str      # file name inside the LaTeX work folder (for Markdown, the PDF it becomes)
    source: Path
    kind: str      # "pdf", "image" or "markdown"
    pages: str = "-"  # as \includepdf takes them: "-" (all), "1" or "{1-3,7}"
    footer: str = ""  # Markdown: LaTeX for its pages' footer (item, enclosure, report)


@dataclass
class Packet:
    """LaTeX source plus the enclosure files it includes."""
    source: str
    attachments: list[Attachment] = field(default_factory=list)


def _template(name: str = "packet.tex") -> jinja2.Template:
    """A LaTeX template, with Jinja delimiters that don't clash with LaTeX braces."""
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(TEMPLATES),
        block_start_string="<%", block_end_string="%>",
        variable_start_string="<<", variable_end_string=">>",
        comment_start_string="<#", comment_end_string="#>",
        trim_blocks=True, lstrip_blocks=True,
        autoescape=False, undefined=jinja2.StrictUndefined,
    )
    return env.get_template(name)


def _summary_cells(row: Row) -> list[str]:
    """The four summary-table cells for a row; overdue rows are bold."""
    cells = [f"\\mbox{{{row.item.id}}}", tex(row.item.title), tex(row.evolution), tex(row.item.last_cell)]
    return [f"\\textbf{{{c}}}" for c in cells] if row.overdue else cells


def _procedure_steps(text: str) -> list[str]:
    """One step per non-blank line; leading bullets, [ ] or numbers are dropped."""
    return [tex(_STEP_PREFIX.sub("", line).strip()) for line in text.splitlines() if line.strip()]


def _sheet_meta(row: Row) -> str:
    """The line under the sheet header: schedule and round, or severity and
    source; closing date; pause."""
    item, parts = row.item, []
    if item.defect:
        parts.append(f"\\textbf{{Severity:}} {SEVERITIES[item.severity]}")
        if item.source:
            parts.append(f"\\textbf{{Source:}} {tex(item.source)}")
    if item.recurring:
        parts.append(f"\\textbf{{Schedule:}} {tex(item.task_schedule.describe())}")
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
           attach: str) -> tuple[dict, list[Attachment]]:
    """Template context for one item's sheet, and the enclosures to print behind it
    (`attach` is one of ENCLOSURE_MODES; PDFs, photos and Markdown only).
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
        new = bool(e.added and e.added > start)
        printed = bool(kind and path.exists() and e.pages != "none"
                       and (attach == "all" or attach == "new" and new))
        if kind and printed:
            name = f"enc-{item.id}-{n}{'.pdf' if kind == 'markdown' else path.suffix.lower()}"
            footer = (f"\\textbf{{{item.id}}}\\enspace {tex(item.title)}\\enspace\\textbullet\\enspace "
                      f"{tex(e.title)}\\hfill Report {long(end)}")
            pages = "1" if kind == "image" else f"{{{e.pages}}}" if e.pages else "-"
            attachments.append(Attachment(name, path, kind, pages, footer))
        enclosures.append({"title": tex(e.title), "file": tex(Path(e.file).name),
                           "added": short(e.added), "printed": printed, "pages": e.pages})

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
                        for c in (row.parts if item.part_seasons and row.parts is not None else item.consumables)],
        "consumables_heading": "this round" if item.part_seasons else "replaced each time",
        "enclosures": enclosures,
        "attachments": [{"name": a.name, "pages": a.pages} for a in attachments],
    }, attachments


def select_sheets(summary: Summary, mode: str) -> list[Row]:
    """The rows that get a sheet: "all", "changed" (not No Change) or "none"."""
    if mode not in ("all", "changed", "none"):
        raise ValueError(f"sheets must be all, changed or none (got {mode!r})")
    return [r for r in summary.rows() if mode == "all" or (mode == "changed" and r.changed)]


def build_packet(store: Store, d: date, sheets: str | None = None,
                 enclosures: str | None = None, summary: Summary | None = None) -> Packet:
    """The LaTeX for the report dated `d`. `sheets` and `enclosures` default to config."""
    cfg = store.config()
    summary = summary or build_summary(store, d)
    attach = enclosures or cfg["enclosures"]
    if attach not in ENCLOSURE_MODES:
        raise ValueError(f"enclosures must be new, all or none (got {attach!r})")
    cells = {p: [_summary_cells(r) for r in sec.rows] for p, sec in summary.sections.items()}

    sheet_ctx, attachments = [], []
    for row in select_sheets(summary, sheets or cfg["sheets"]):
        ctx, att = _sheet(row, store, cfg, (summary.window_start, summary.date), attach)
        sheet_ctx.append(ctx)
        attachments += att

    source = _template().render(
        title=f"Biweekly Maintenance Record {long(d)}",
        qr=any(s["qr"] for s in sheet_ctx),
        cover=None,
        footer=f"Report {long(d)}",
        date=long(d),
        pages=paginate(summary.sections, cells),
        any_overdue=any(r.overdue for r in summary.sections["P"].rows),
        notes=rich(summary.notes),
        sheets=sheet_ctx,
    )
    return Packet(source, attachments)


def _cover_packet(store: Store, today: date, rows: list[Row], attach: str, cover: dict,
                  cells: list[list[str]], title: str, footer: str) -> Packet:
    """A cover page (`cover`: its titlebar, heading, right, blurb, empty, spec,
    header, stretch and foot) with a table of `cells`, then a sheet per row."""
    cfg = store.config()
    sheets, attachments = [], []
    for n, row in enumerate(rows, 1):
        ctx, att = _sheet(row, store, cfg, (today, today), attach)
        ctx["label"] = f"sheetend:{row.item.id}:{n}"  # a task due twice gets two sheets
        sheets.append(ctx)
        attachments += att
    ncols = len(cells[0]) if cells else cover["header"].count("&") + 1
    source = _template().render(
        title=title, date=long(today), pages=[], any_overdue=False, notes="", sheets=sheets,
        qr=any(s["qr"] for s in sheets), footer=footer,
        cover={**cover, "rows": _shaded(cells + [None] * 3), "rows_filled": bool(rows), "ncols": ncols},
    )
    return Packet(source, attachments)


def build_checklist(store: Store, season: str, today: date) -> Packet:
    """The seasonal checklist's LaTeX: a cover listing every scheduled ongoing
    task due in the next `season` (the current one if we're in it), then a sheet
    for each listing. Nothing is stored; it's a paper aid."""
    occ, rows = season_checklist(store, season, today)
    cells = [["\\tickbox", f"\\mbox{{{r.item.id}}}", tex(r.item.title), tex(r.evolution), "", ""] for r in rows]
    season_tex = tex(occ.label)
    cover = {"titlebar": "Seasonal Maintenance Checklist", "heading": season_tex,
             "right": f"{long(occ.start)} -- {long(occ.end)}",
             "blurb": f"Every scheduled ongoing task due this season, as of {long(today)}; "
                      "its tracking sheet follows.",
             "empty": "Nothing is scheduled for this season.",
             "spec": "|c|L{0.75in}|L{\\dimexpr\\linewidth-0.5in-0.3in-0.75in-0.8in-0.85in-0.7in"
                     "-12\\tabcolsep-7\\arrayrulewidth\\relax}|L{0.8in}|L{0.85in}|L{0.7in}|",
             "header": " & Item & Title & Due & Date done & Initials", "stretch": "1.7",
             "foot": f"\\textbf{{{season_tex}}}\\enspace checklist"}
    return _cover_packet(store, today, rows, "none", cover, cells,
                         f"Seasonal Maintenance Checklist {occ.label}", f"{season_tex} checklist")


def build_defects(store: Store, today: date, include_closed: bool = False, enclosures: str = "none") -> Packet:
    """The Defects report's LaTeX: a cover listing every open defect, most
    serious first (closed ones after, with `include_closed`), then each one's
    sheet with its enclosures (`enclosures`: all or none). Never stored."""
    if enclosures not in ("all", "none"):
        raise ValueError(f"enclosures must be all or none (got {enclosures!r})")
    rows = defect_rows(store, today, include_closed)

    def status(r: Row) -> str:
        """Open, or Closed with its date and note."""
        if r.closed_on is None:
            return r.evolution
        note = closing_note(r.item, r.closed_on)
        return f"{r.evolution} {short(r.closed_on)}" + (f": {tex(note)}" if note else "")

    cells = [[f"\\mbox{{{r.item.id}}}", tex(r.item.title), SEVERITIES[r.item.severity], short(r.item.origin),
              tex(r.item.source), status(r)] for r in rows]
    cover = {"titlebar": "Known Defects", "heading": "All defects" if include_closed else "Open defects",
             "right": long(today),
             "blurb": ("Every defect on file, open ones first, most serious first" if include_closed
                       else "Every open defect, most serious first") + "; its tracking sheet follows.",
             "empty": "No defects are recorded." if include_closed else "No open defects are recorded.",
             "spec": "|L{0.6in}|L{\\dimexpr\\linewidth-0.5in-0.6in-0.65in-0.75in-1.3in-1.5in"
                     "-12\\tabcolsep-7\\arrayrulewidth\\relax}|L{0.65in}|L{0.75in}|L{1.3in}|L{1.5in}|",
             "header": "Item & Title & Severity & Found & Source & Status", "stretch": "1.3",
             "foot": "\\textbf{Defects}\\enspace report"}
    return _cover_packet(store, today, rows, enclosures, cover, cells, f"Known Defects {long(today)}",
                         "Defects report")


def render_pdf(store: Store, d: date, sheets: str | None = None, enclosures: str | None = None,
               summary: Summary | None = None) -> tuple[bytes, list[str]]:
    """Returns (pdf, warnings). If an enclosure breaks the build, the packet
    is rebuilt without enclosures and a warning names them."""
    packet = build_packet(store, d, sheets, enclosures, summary)
    try:
        return compile_pdf(packet.source, packet.attachments), []
    except LatexError as exc:
        if not packet.attachments:
            raise
        pdf = compile_pdf(build_packet(store, d, sheets, "none", summary).source)
        names = ", ".join(f"{a.source.parent.name}/{a.source.name}" for a in packet.attachments)
        cause = next((l for l in str(exc).splitlines() if l.startswith("!")), "")
        return pdf, [f"Enclosures were left out because LaTeX couldn't include them ({names}). {cause}".strip()]


def compile_pdf(source: str, attachments: list[Attachment] | None = None,
                engine: str = "pdflatex") -> bytes:
    """Compile LaTeX in a temporary folder, with the enclosures it includes
    (Markdown ones rendered to PDF first), and return the PDF."""
    with tempfile.TemporaryDirectory(prefix="housemaint-") as tmp:
        work = Path(tmp)
        shutil.copyfile(QRCODE_STY, work / QRCODE_STY.name)
        for a in attachments or []:
            if a.kind == "markdown":
                _markdown_pdf(a, work)
            else:
                shutil.copyfile(a.source, work / a.name)
        return _run_latex(engine, work, "report", source).read_bytes()


def _markdown_pdf(a: Attachment, work: Path) -> None:
    """Render a Markdown enclosure to work/<a.name> with LuaLaTeX. Images it
    names are looked up beside it, among the item's other enclosures."""
    job = Path(a.name).stem
    shutil.copyfile(a.source, work / f"{job}.md")
    source = _template("markdown.tex").render(file=f"{job}.md", footer=a.footer)
    _run_latex("lualatex", work, job, source, {"TEXINPUTS": f"{a.source.parent}{os.pathsep}"})


def _run_latex(engine: str, work: Path, job: str, source: str, env: dict | None = None) -> Path:
    """Write <job>.tex in `work` and compile it, re-running while LaTeX asks
    (for "Page x of y"); returns the PDF's path."""
    exe = shutil.which(engine)
    if not exe:
        raise LatexError(f"{engine} was not found. Install a TeX distribution (TeX Live or MiKTeX), "
                         "or use --tex to write the .tex file only.")
    (work / f"{job}.tex").write_text(source, encoding="utf-8")
    pdf, log_path = work / f"{job}.pdf", work / f"{job}.log"
    for _ in range(3):
        proc = subprocess.run([exe, "-interaction=nonstopmode", "-halt-on-error", f"{job}.tex"],
                              cwd=work, capture_output=True, text=True, errors="replace", timeout=300,
                              env={**os.environ, **(env or {})}, check=False)  # returncode read below
        log = log_path.read_text(errors="replace") if log_path.exists() else proc.stdout
        if proc.returncode != 0 or not pdf.exists():
            lines = log.splitlines()
            first = next((i for i, l in enumerate(lines) if l.startswith("!")), None)
            raise LatexError(f"LaTeX failed{'' if job == 'report' else f' on {job}'}:\n" + "\n".join(
                lines[first:first + 8] if first is not None else lines[-20:]))
        if "Rerun to get" not in log and "Rerun LaTeX" not in log:
            break
    return pdf
