"""Turn plain text from the item files into safe LaTeX."""

from __future__ import annotations

import re

_SPECIAL = {
    "\\": r"\textbackslash{}",
    "&": r"\&",
    "%": r"\%",
    "$": r"\$",
    "#": r"\#",
    "_": r"\_",
    "{": r"\{",
    "}": r"\}",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
    "<": r"\textless{}",
    ">": r"\textgreater{}",
    "|": r"\textbar{}",
}
_SPECIAL_RE = re.compile("|".join(re.escape(c) for c in _SPECIAL))
# 2nd, 21st, 3rd ... get a superscript suffix, as LibreOffice's autocorrect does.
_ORDINAL_RE = re.compile(r"\b(\d+)(st|nd|rd|th)\b")
_BULLET_RE = re.compile(r"^(\s*)[-*•]\s+(.*)$")


def tex(text: object) -> str:
    """Escape one line of text."""
    s = "" if text is None else str(text)
    s = _SPECIAL_RE.sub(lambda m: _SPECIAL[m.group(0)], s)
    s = _ORDINAL_RE.sub(r"\1\\textsuperscript{\2}", s)
    return s


def rich(text: str | None) -> str:
    """Multi-line text -> LaTeX.

    * A blank line starts a new paragraph.
    * Other line breaks are kept.
    * Lines starting with "- " (or "* ") become bullets; indent by two
      spaces per level for sub-bullets.
    """
    if not text or not text.strip():
        return ""
    out: list[str] = []
    para: list[str] = []
    depth = 0  # open itemize environments

    def flush_para() -> None:
        """Emit the pending paragraph, keeping its line breaks."""
        if para:
            out.append("\\\\\n".join(para) + "\\par")
            para.clear()

    def set_depth(target: int) -> None:
        """Open or close itemize environments until `target` are open."""
        nonlocal depth
        while depth < target:
            out.append("\\begin{itemize}")
            depth += 1
        while depth > target:
            out.append("\\end{itemize}")
            depth -= 1

    for raw in text.replace("\r\n", "\n").split("\n"):
        line = raw.rstrip()
        bullet = _BULLET_RE.match(line)
        if bullet:
            flush_para()
            level = min(len(bullet.group(1).expandtabs(2)) // 2 + 1, 3)
            set_depth(min(level, depth + 1))
            out.append("\\item " + tex(bullet.group(2)))
        elif not line.strip():
            flush_para()
            set_depth(0)
            if out and out[-1] != "\\medskip":
                out.append("\\medskip")
        else:
            set_depth(0)
            para.append(tex(line.strip()))
    flush_para()
    set_depth(0)
    while out and out[-1] == "\\medskip":
        out.pop()
    return "\n".join(out)
