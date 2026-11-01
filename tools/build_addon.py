"""Assemble the Home Assistant add-on folder: dist/housemaint/.

    python tools/build_addon.py [output folder]

It contains addon/ (config.yaml, Dockerfile, docs, icons) plus the program's
source under app/, so Home Assistant can build the image on the Pi. Copy the
whole folder to the Pi's /addons share (as /addons/housemaint), then in Home
Assistant: Settings > Add-ons > Add-on store > ⋮ > Check for updates.
"""

from __future__ import annotations

import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP = shutil.ignore_patterns("__pycache__", "*.pyc", "fonts")  # fonts are fetched in the image


def version() -> str:
    """The program's version, from src/housemaint/__init__.py."""
    return re.search(r'__version__ = "([^"]+)"', (ROOT / "src/housemaint/__init__.py").read_text())[1]


def build(out: Path) -> Path:
    """Write the add-on folder to `out` (replacing it) and return it."""
    config = (ROOT / "addon/config.yaml").read_text(encoding="utf-8")
    found = re.search(r'^version: "([^"]+)"', config, re.M)[1]
    if found != version():
        raise SystemExit(f"addon/config.yaml says {found} but the program is {version()}")
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(ROOT / "addon", out, ignore=SKIP)
    shutil.copy(ROOT / "CHANGELOG.md", out / "CHANGELOG.md")
    app = out / "app"
    shutil.copytree(ROOT / "src", app / "src", ignore=SKIP)
    for name in ("pyproject.toml", "README.md"):
        shutil.copy(ROOT / name, app / name)
    return out


if __name__ == "__main__":
    dest = build(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "dist" / "housemaint")
    print(f"Add-on {version()} written to {dest}")
