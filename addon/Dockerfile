# House Maintenance add-on image, built on the device by Home Assistant's
# Supervisor from the release tagged v<add-on version> on GitHub.
FROM ghcr.io/home-assistant/base-python:3.13-alpine3.24
# The Supervisor passes the add-on's version; the default keeps local builds
# on the matching release (a test checks it equals the program's version).
ARG BUILD_VERSION=1.4.0

# pdflatex with only the TeX Live parts the report uses (see render.py); LuaLaTeX
# and the latexextra collection for the markdown package (Markdown enclosures);
# git for the data folder's history, and the SSH client (ssh and ssh-keygen)
# to push it to GitHub. Git runs as root on files that arrive over Samba, so
# it is told to trust any folder.
RUN apk add --no-cache git openssh-client texlive texmf-dist-latexrecommended texmf-dist-fontsrecommended \
        texlive-luatex texmf-dist-latexextra \
    && git config --system --add safe.directory '*'

# The program at the release's tag, its exactly pinned libraries, and the web
# page's font saved into the image so it works offline (if the download fails,
# the page falls back to the system font).
RUN git clone --depth 1 --branch "v${BUILD_VERSION}" https://github.com/mattkab2/housemaint.git /tmp/src \
    && pip install --no-cache-dir -r /tmp/src/addon/requirements.txt \
    && pip install --no-cache-dir --no-deps /tmp/src \
    && python3 /tmp/src/addon/fetch_fonts.py \
    && rm -rf /tmp/src

# Fail the build, not the first report, if TeX is missing anything.
RUN python3 -m housemaint.addon --self-test

CMD ["python3", "-m", "housemaint.addon"]
