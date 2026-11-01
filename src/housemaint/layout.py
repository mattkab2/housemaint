"""Lay the summary tables out on one or more landscape pages.

Space is counted in table rows. A summary column holds COLUMN_UNITS rows:
each table costs two header rows plus its own rows, and the gap between two
tables in a column costs one. The default table sizes (15 corrective +
11 proactive in the left column, 13 ongoing above the notes box on the right)
use exactly one column each, as on the LibreOffice page.

If everything fits, empty rows are added up to each table's minimum.
Otherwise the tables keep one empty row each and flow onto
continuation pages ("... (continued)"). Corrective and proactive fill the
left column of page 1, ongoing the right column above the notes box, and
whatever is left goes onto the next pages, left column then right.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .engine import Section

COLUMN_UNITS = 31
NOTES_MIN_UNITS = 6   # keep at least ~1.2 in for the notes box
HEADER_UNITS = 2
# Column widths (Item, Evolution, last column); the Title takes the rest. Ongoing
# tasks have longer IDs (P-HVAC01) and shorter Evolution and Scheduling values.
WIDTHS = {"R": ("0.42in", "0.98in", "1.0in"), "Q": ("0.42in", "0.98in", "1.0in"),
          "P": ("0.75in", "0.88in", "0.86in")}


@dataclass
class TableRow:
    """One table row, already escaped for LaTeX."""
    cells: list[str] | None   # None = empty row left for handwriting
    shaded: bool = False


@dataclass
class TablePiece:
    """A table, or the part of one that fits in a column."""
    name: str
    last_column: str
    rows: list[TableRow]
    continued: bool = False
    widths: tuple[str, str, str] = ("0.42in", "0.98in", "1.0in")  # Item, Evolution, last column


@dataclass
class SummaryPage:
    """One landscape summary page; only the first has the notes box."""
    left: list[TablePiece] = field(default_factory=list)
    right: list[TablePiece] = field(default_factory=list)
    notes: bool = False
    continued: bool = False


def _units(column: list[TablePiece]) -> int:
    """Rows of space a column's pieces use, gaps included."""
    return sum(HEADER_UNITS + len(p.rows) for p in column) + max(len(column) - 1, 0)


def _piece(section: Section, rows: list[list[str] | None], continued: bool) -> TablePiece:
    """A table piece with alternate rows shaded, starting with the first."""
    shaded = [TableRow(cells, i % 2 == 0) for i, cells in enumerate(rows)]
    name = section.category.name + (" (continued)" if continued else "")
    return TablePiece(name, section.category.last_column, shaded, continued,
                      WIDTHS[section.category.prefix])


def paginate(sections: dict[str, Section], cells: dict[str, list[list[str]]]) -> list[SummaryPage]:
    """Lay out the summary; `cells` holds the filled-in rows for each prefix (R, Q, P)."""
    r, q, p = sections["R"], sections["Q"], sections["P"]
    nr, nq, np_ = len(cells["R"]), len(cells["Q"]), len(cells["P"])

    # Single page: pad to the minimum sizes, giving up empty rows if needed.
    tr = max(nr + 1, r.min_rows)
    tq = max(nq + 1, q.min_rows)
    while 2 * HEADER_UNITS + 1 + tr + tq > COLUMN_UNITS:
        if tr - nr >= tq - nq and tr > nr + 1:
            tr -= 1
        elif tq > nq + 1:
            tq -= 1
        else:
            break
    right_cap = COLUMN_UNITS - 1 - NOTES_MIN_UNITS - HEADER_UNITS
    tp = min(max(np_ + 1, p.min_rows), max(right_cap, np_ + 1))
    if 2 * HEADER_UNITS + 1 + tr + tq <= COLUMN_UNITS and tp <= right_cap:
        pad = lambda rows, total: rows + [None] * (total - len(rows))
        return [SummaryPage(
            left=[_piece(r, pad(cells["R"], tr), False), _piece(q, pad(cells["Q"], tq), False)],
            right=[_piece(p, pad(cells["P"], tp), False)],
            notes=True,
        )]

    # Overflow: one empty row per table, flowed across columns and pages.
    queue = [[sections[k], cells[k] + [None], False] for k in ("R", "Q", "P")]
    first = SummaryPage(notes=True)
    _fill(first.left, queue[:2], COLUMN_UNITS)
    _fill(first.right, queue[2:], COLUMN_UNITS - 1 - NOTES_MIN_UNITS)
    pages = [first]
    while any(rows for _, rows, _ in queue):
        page = SummaryPage(continued=True)
        _fill(page.left, queue, COLUMN_UNITS)
        _fill(page.right, queue, COLUMN_UNITS)
        pages.append(page)
    return pages


def _fill(column: list[TablePiece], queue: list[list], capacity: int) -> None:
    """Move rows from the queue's [section, rows, started] entries into `column`
    until it holds `capacity` units; stops at the first table that doesn't fit."""
    for entry in queue:
        section, rows, started = entry
        if not rows:
            continue
        gap = 1 if column else 0
        room = capacity - _units(column) - gap - HEADER_UNITS
        if room < 1:
            return
        take = min(len(rows), room)
        column.append(_piece(section, rows[:take], started))
        rest = rows[take:]
        if rest == [None]:
            rest = []  # don't continue a table onto a new page just for its empty row
        entry[1], entry[2] = rest, True
        if rest:
            return  # this column is full
