# House Maintenance add-on image. Built on the Pi by Home Assistant from the
# folder tools/build_addon.py makes (the program's source is in app/).
FROM ghcr.io/home-assistant/base-python:3.13-alpine3.24

# pdflatex with only the TeX Live parts the report uses (see render.py); LuaLaTeX
# and the latexextra collection for the markdown package (Markdown enclosures);
# git for the data folder's history, and the SSH client (ssh and ssh-keygen)
# to push it to GitHub. Git runs as root on files that arrive over Samba, so
# it is told to trust any folder.
RUN apk add --no-cache git openssh-client texlive texmf-dist-latexrecommended texmf-dist-fontsrecommended \
        texlive-luatex texmf-dist-latexextra \
    && git config --system --add safe.directory '*'

COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

COPY app /tmp/app
RUN pip install --no-cache-dir --no-deps /tmp/app && rm -rf /tmp/app

# The web page's font, saved into the image so it works offline
# (if the download fails, the page falls back to the system font).
COPY fetch_fonts.py /tmp/fetch_fonts.py
RUN python3 /tmp/fetch_fonts.py && rm /tmp/fetch_fonts.py

# Fail the build, not the first report, if TeX is missing anything.
RUN python3 -m housemaint.addon --self-test

CMD ["python3", "-m", "housemaint.addon"]
