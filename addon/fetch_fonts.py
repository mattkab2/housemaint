"""Save IBM Plex Sans (400, 500, 600) into the installed web page's static/fonts/.

Run during the image build. It asks Google Fonts for the stylesheet, downloads
each font file it names and rewrites the stylesheet to point at the copies.
On any failure it says so and exits 0: the page then uses the system font.
"""

import re
import sys
import urllib.request
from pathlib import Path

CSS_URL = "https://fonts.googleapis.com/css2?family=IBM+Plex+Sans:wght@400;500;600&display=swap"
# Google Fonts only serves woff2 to browsers it recognises.
AGENT = "Mozilla/5.0 (X11; Linux aarch64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"


def fetch(url: str) -> bytes:
    """GET `url` as a browser would."""
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": AGENT}), timeout=60) as r:
        return r.read()


def main() -> int:
    """Download the fonts; always exit 0."""
    import housemaint.web
    out = Path(housemaint.web.__file__).parent / "static" / "fonts"
    try:
        css = fetch(CSS_URL).decode("utf-8")
        urls = sorted(set(re.findall(r"url\((https://[^)]+\.woff2)\)", css)))
        if not urls:
            raise ValueError("no woff2 files in the stylesheet")
        out.mkdir(parents=True, exist_ok=True)
        for n, url in enumerate(urls, 1):
            (out / f"plex-{n}.woff2").write_bytes(fetch(url))
            css = css.replace(url, f"plex-{n}.woff2")
        (out / "plex.css").write_text(css, encoding="utf-8")
        print(f"fonts: saved {len(urls)} files to {out}")
    except (OSError, ValueError) as exc:
        print(f"fonts: not saved ({exc}); the page will use the system font", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
