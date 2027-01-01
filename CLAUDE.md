# CLAUDE.md

Context for Claude Code working in this repository. The README is the user
manual; this file is how the project is built, what has been decided, and how
the owner likes to work.

## What this is

`housemaint` tracks a house's maintenance and prints a biweekly report. It
replaced a set of LibreOffice documents. Four categories:

- **R** corrective (repairs): `R001`, `R002`, ...
- **Q** proactive (improvements): `Q001`, ...
- **P** ongoing, recurring tasks: `P-` + a four-letter type + a number within
  the type, e.g. `P-HVAC01`. Types (`ongoing_types` in config): APPL, ELEC,
  EXTR, HVAC, INTR, PLMB, SAFE, YARD. Sprinkler work counts as PLMB. Items sort
  on the whole ID, which groups the types without explicit subheadings.
- **D** defects: `D001`, ... Known problems on file, with `severity` (hazard,
  major, minor) and `source`. Never on the biweekly report
  (`Category.biweekly`); only closed (a `completed` event, shown "Closed") or
  reopened. The Defects report (`render.build_defects`) prints them on request.

The output is a LaTeX PDF: a landscape summary page, then a portrait
"Maintenance Tracking Form" per item. There is a CLI (`maint`) and a
Material-style Flask web page. In production it runs as a **Home Assistant
add-on installed from this public GitHub repository** on a Raspberry Pi 5 (HA
at http://homeassistant.local).

## Layout

```
src/housemaint/
  model.py     Item, LogEntry, Event, Enclosure; EVENTS documents every history event
  schedule.py  Seasonal / Interval / Annual / AsNeeded schedules and rounds
  seasons.py   seasons start on the 21st; next_occurrence()
  engine.py    replay() rebuilds an item's state from its history; evaluate() gives
               its report row (the Evolution label); build_summary; season_checklist
  store.py     the data folder: JSON files, lock, git commits, IDs, renumbering, links
  actions.py   every change (CLI and web both call these): lock, mutate, stamp `by`, save, commit
  migrate.py   DATA_VERSION and MIGRATIONS (rules are in the module docstring)
  render.py, latex.py, layout.py, templates/packet.tex   the PDF (Jinja with << >>, <% %>, <# #>)
  check.py     `maint check`
  cli.py       `maint` commands
  web/         Flask app, templates, static (app.css, app.js)
  ha.py, mqtt.py   consumable status to Home Assistant over MQTT (own minimal MQTT 3.1.1 client)
  push.py      Copy on GitHub: daily push of the data folder with a deploy key (Pusher)
  export.py    export/status.json, each item's derived status for readers of the copy
  addon.py     add-on start-up, Supervisor API, --self-test
docs/roadmap.md   next releases (agreed and proposed), deferred, decided against
addon/         config.yaml, Dockerfile, requirements.txt (exact pins), DOCS.md, CHANGELOG.md, fetch_fonts.py
repository.yaml   makes the repository a Home Assistant add-on repository
tests/         unittest; fixtures/ and golden/ are a made-up house (see below)
```

## Commands

```
poetry install --all-extras                                  # the environment: web extra, mypy, ruff
poetry run python -W error::ResourceWarning -m unittest discover -s tests   # all tests
poetry run python -m housemaint.addon --self-test           # what the image build runs
poetry run python tests/test_upgrade.py --update-golden     # only when a printout change is intended; review the diff
poetry run ruff check .                                     # lint (default rules)
poetry run mypy                                             # type check (settings in pyproject.toml)
```

Tests, ruff and mypy clean before done. Add dependencies with `poetry add`
(dev tools: `--group dev`), never by editing the lists. The image installs
`addon/requirements.txt`, not the lock: after changing a runtime dependency,
set its pins to the versions in `poetry.lock` (a test checks they agree).

Tests needing pdflatex, lualatex + the markdown package, or Flask skip themselves when those are missing.

## How it works (the parts that are easy to break)

- **Event-sourced history.** An item's state is never stored; `engine.replay`
  rebuilds it from `history` events plus the log. Report labels come from
  events dated inside the report window `(previous issued report, report date]`.
  Reports fall every 14 days from 2026-10-04.
- `imported` events carry labels from the old LibreOffice summaries and only
  exist where the engine can't derive the label. `created` means an item is
  listed from max(origin, created). Closing an item clears any pause.
- `linked`/`unlinked` and `corrected` events never affect the report.
- **As-needed** tasks open a round on a status event or a completion; their
  deadline is `NEVER` (date.max), label "Needed".
- **Data format** is versioned (currently 8: 1 imported, 2 typed P IDs,
  3 consumables, 4 links, 5 part seasons, 6 defects, 7 enclosure pages, 8 if-needed consumables). Any new stored field means: raise
  `DATA_VERSION`, add a migration (a no-op lambda is fine for an optional field, so older
  code refuses the data instead of silently dropping the field), freeze a
  fixture `tests/fixtures/data-vN` by copying the newest fixture and letting
  the program upgrade it. Migrations snapshot to `.snapshots/` first and newer
  data is refused (NewerDataError).
- **Renumbering** (a P task changing type) keeps the old ID findable
  (`former_ids`), moves enclosures, and rewrites links in other items. `next_id`
  never reuses a former ID.
- **Links** are symmetric "related" links stored on both items
  (`related: [...]`), shown in the web panel and as a line on printed sheets.
- **Backdated reports** print log entries and enclosures only up to the report
  date; text fields (comments, next steps, ...) are printed as they are now.
- **Consumables** are all replaced by every completion, unless some have their
  own seasons or are `if_needed`: then the task is tracked part by part
  (`Item.by_part`), and an if-needed part is never due.
- **Procedures** are stored as typed; `model.procedure_blocks` splits them into
  headings (`## `, optional with `## If needed`) and numbered steps, for both
  the sheet and the panel's Procedure tab.
- **Sheets:** `sheets: changed` (default) leaves out items marked "No Change".
  `enclosures: new` (default) prints enclosures added in the window behind
  their sheet; `all` prints those added up to the report date; `none` none.
  The Reports page's drop-downs override both for Preview and Issue.
- **An enclosure's `pages`** (all, none or a range) go into `\includepdf` as
  they are, so `Enclosure` validates them on load. A page past the end or an
  encrypted PDF fails the build and drops every enclosure, so
  `render.check_pages` (it counts with pdflatex) and `render.pdf_problem`
  refuse both when the file is attached or changed.
- **Markdown enclosures** (`.md`) print from the unchanged file: each is built
  on its own with LuaLaTeX and the `markdown` package (`templates/markdown.tex`,
  `render._markdown_pdf`) and included like a PDF. The main report stays on
  pdflatex without shell escape. Images resolve among the item's enclosures
  (TEXINPUTS) and are shrunk to fit. The image adds texlive-luatex and
  texmf-dist-latexextra (~350 MB).
- **Seasonal checklist:** calendar-scheduled P tasks due in the next occurrence
  of the chosen season, a line per due date and a sheet per occurrence; built
  on request, never stored. It and the Defects report share the template's
  `cover` block (`render._cover_packet`).

## Web page rules

- Every form posts and redirects via `_back()`, which **must** prepend
  `request.script_root`. Under HA ingress a bare path loads Home Assistant
  inside itself (this was a real bug).
- One item editor (`_editor.html`): the `editor` macro is New item without an
  item, and `?edit=ID` opens it on one from any page. It and the Notes tab post
  to `/item/<id>/edit` (`actions.edit_item`: one commit, only what differs).
  Such forms (`data-guard`) are sent by app.js, which gets errors back as text
  so the form stays open, and otherwise the address to go to (`_go`).
- Only the ingress proxy may connect (`allowed_peers`: 172.30.32.2, 127.0.0.1).
  The signed-in user comes from `X-Remote-User-*` headers and is stamped as `by`.
- Templates that use macros needing context import them `with context`.
- Phone layout lives in one `@media (max-width: 600px)` block in app.css (bottom
  nav, two-line report rows, full-screen panel, More menu as a bottom sheet,
  16px inputs). QR codes on sheets open `/item/<id>` on a phone, so check new
  panel features at 390px wide.
- Flask doesn't reload templates without debug; restart the server after editing them.

## Home Assistant add-on

- Installed from this repository as an **add-on repository** (since 1.3.0;
  decided 2026-12-11 for simpler updates, accepting that QR codes printed
  before the move broke). The Supervisor builds `addon/Dockerfile` on the
  device, which clones the release tagged `v<version>`: the repository must
  stay public and the tag must be pushed before the version bump reaches
  users. Slug `<prefix>_housemaint` (prefix from the repository URL). Data
  folder `/addon_configs/<prefix>_housemaint` (mapped to `/config`),
  git-versioned on the Pi, included in HA backups. Before 1.3.0 it was a local
  add-on (`local_housemaint`); moving is in addon/DOCS.md.
- `qr_link`'s `{slug}` is filled at start-up from the Supervisor
  (`/addons/self/info`); unknown slug means no QR codes, never a wrong link.
- Options: `qr_link`, `sheets`, `enclosures`, `git_history`, `mqtt`, `backup_repo`.
- The add-on's private storage is `/data` (`addon.PRIVATE`): options.json,
  mqtt_published.json, `ssh/` (deploy key, known_hosts) and backup_status.json.
  Nothing secret or add-on-internal goes in the data folder, which is pushed.
- MQTT: Mosquitto is installed and working; entity names like
  `sensor.housemaint_<task id>_remaining` are confirmed in the owner's HA.
  Unique IDs and the client ID don't include the slug, so entities survive a
  slug change; two instances must never run at once. The add-on looks for
  the broker every minute until it finds one (start order after a reboot
  varies). One-way only. Percent remaining stops at 0 when
  overdue. Topic contract is in addon/DOCS.md; the owner's other app,
  **mfdHome**, reads `housemaint/consumables`. Keep that contract stable.
- `requirements.txt` uses exact pins; the Dockerfile pins the base image; the
  image build runs `--self-test`, so a missing TeX package fails the build.

## Release procedure

1. Tests pass; ruff and mypy are clean.
2. Same version in `pyproject.toml`, `src/housemaint/__init__.py`,
   `addon/config.yaml` and the Dockerfile's `BUILD_VERSION` default (tests
   enforce it); new section at the top of `addon/CHANGELOG.md`.
3. Commit, `git tag -a vX.Y.Z`, push the commit and tag together
   (`git push origin main vX.Y.Z`).
4. Owner updates: Settings → Apps → Install app → ⋮ → Check for updates, Update (with "Back up
   before updating" ticked). The image builds on the Pi from the tag.

## Data and privacy

- **This repository is public.** No real household data, secrets, tokens,
  keys, addresses or house-specific entity IDs in it, in any commit.
  `tests/fixtures` and `tests/golden` are a made-up house with the same shape of history as the real
  one (the engine reproduces its 8 old summaries). Don't copy anything from the
  real data folder into tests, examples or docs.
- `data/` is git-ignored (the CLI's default data folder).

## Copy on GitHub (push.py, export.py)

- The data folder is pushed to a **separate private repository** (the
  `backup_repo` option), never the code repository. Everything in the folder
  goes, with full history. The home wiki reads it there.
- Once a day at about 03:00 (HA's time zone), plus at start-up if the last
  success is over a day old, plus **Push now** on the Reports page (in the
  background; never blocks the request). A scheduled push is skipped when HEAD
  is what was pushed last.
- `HEAD` goes to the remote's `main` (`<sha>:refs/heads/main`), whatever the
  local branch. **Never force, pull or merge.** A rejected push is reported
  ("create the repository again empty"), not resolved.
- The **deploy key** is generated in `/data/ssh` (never the data folder) and
  passed via `GIT_SSH_COMMAND` in the subprocess environment, not git config.
  GitHub's host keys are pinned in `push.GITHUB_KNOWN_HOSTS`; other hosts are
  trusted on first use. The private key is never logged or shown.
- The data folder's lock is held only while `export.refresh` rewrites and
  commits `export/status.json`, not during the push.
- `export/status.json` is **the wiki's way in**: derived, never read back, so
  no data-format bump; `maint check` ignores `export/`. It holds nothing that
  changes daily, and is rewritten only when its content changes. Raise
  `export.EXPORT_VERSION` if a field changes meaning or is removed; document
  fields in addon/DOCS.md "Reading the data".

## Decisions already made

- Links: one kind, "related", symmetric; shown in the panel and on sheets.
- HA backups are the backup; the GitHub copy (above) exists so other programs
  can read the data, and happens to be off the Pi too.
- Deferred, decided against, and what's next: docs/roadmap.md.
- Paper attachments and starter P tasks are added by the owner through the web page.

## How the owner likes to work

- Ask clarifying questions before starting a substantial feature, and give a
  plan for architecture-level changes before building.
- Keep the code lean: periodically make maintainability passes that reduce
  code mass, and keep every comment and docstring current.
- Plain-language text in the UI, logs and docs.
- Every change that could affect stored data must keep updates safe
  (migrations, snapshots, golden printouts).
- The owner tests on the Pi and reports back; give exact steps for what to
  check there.
