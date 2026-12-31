# housemaint

A replacement for the LibreOffice maintenance records. Items are stored as
JSON. The biweekly packet is rendered with LaTeX to match the old layout: a
summary page, one Maintenance Tracking Form per item, and any enclosures added
during the period.

It has a command line (`maint`) and a web page, and runs as a Home Assistant
add-on. Plans: [docs/roadmap.md](docs/roadmap.md).

## Categories

| Prefix | Section on the report   | What it is                        |
|--------|-------------------------|-----------------------------------|
| R      | Corrective Maintenance  | repairs                           |
| Q      | Proactive Maintenance   | improvements                      |
| P      | Ongoing Maintenance     | recurring preventative tasks      |
| D      | (not on the report)     | defects: known problems on file   |

R, Q and D items are numbered R001, Q001, D001, ... Ongoing tasks are numbered within
a type: `P-` plus a four-letter type plus a number, e.g. P-HVAC01. The types
(in `config.json` as `ongoing_types`) are APPL appliances, ELEC electrical,
EXTR exterior, HVAC heating and cooling, INTR interior, PLMB plumbing, SAFE
safety and YARD yard and grounds. The ongoing table sorts by ID, so tasks of
one type sit together. Moving a task to another type gives it a new ID; the
old ID keeps finding it, including from printed QR codes. (Before data format
2, ongoing tasks were P001, P002, ...; those IDs still work too.)

## Defects

A defect is a known problem that isn't being worked on: found by an
inspection, noticed in passing, or reported by a contractor. It's recorded
so every known issue is in one place. Each has a **severity** (hazard, major
or minor) and, optionally, a **source** saying how it was found; attach the
inspection report or photos as enclosures.

Defects are never on the biweekly report. The **Defects report** (Reports
page, or `maint defects`) prints them on request: a cover table of every open
defect, hazards first, then major, then minor, then each one's sheet, with its
severity and source under the title. With "Closed too" (`--all`) the closed
ones follow, each with its closing date and note. Enclosures are left out
unless you ask for them. Like the seasonal checklist, it isn't stored.

A defect is only closed (with an optional note) or reopened; it can't be
deferred, delayed or cancelled. To fix one, open an R or Q item for the work
and link the two if that helps; then close the defect.

## How the report decides what to print

A report dated D covers the period after the previous issued report, up to
and including D. Nothing on it is typed by hand.

**R and Q items.** Open items are listed unless deferred or delayed. Evolution is the biggest
change in the period: Created, then Reopened, then Resumed, then Renamed, then Updated (a log entry, edited
text or a new enclosure), otherwise No Change. A completed or cancelled item
is listed once as Completed or Cancelled, then drops off. An item added with
an earlier origin date (something noticed in April, entered in October) still
shows as Created on the next report.

**P items** repeat in *rounds*, on one of four schedules:

| Schedule | Example | A round is listed... | ...and overdue after | Next round after a completion |
|---|---|---|---|---|
| Seasonal | `--seasons Fa,Sp` | from the start of its season (Mar/Jun/Sep/Dec 21) | the season ends | the next scheduled season after the one it was done in |
| Interval | `--every 90d` (also `2w`, `3mo`, `1y`) | on the last report before it's due | the due date | the interval after the completion date |
| Yearly | `--annually 11/01` | on the last report before it's due | the due date | the next 11/01 more than one report period away (a little early still counts) |
| As needed | `--as-needed` | from when you set its status (Scheduling or In Progress) | never | none until you start it again |

An as-needed task (touch-up painting, say) stays off the report until you
start it, then shows its status until it's done. Its summary column reads
"As Needed". Recording it done without starting it first still counts as a
round, shown once as Completed. It has no notice setting.

**Earlier notice.** Any scheduled P item can be listed earlier, for tasks that need
booking or parts. `maint notice P-HVAC01 4w` makes a seasonal round appear four
weeks before its season, shown as "Starts 09/21". A dated round appears four
weeks before it's due instead of one report period. Finishing a round during
its notice period counts for that round.

**Changing a schedule.** `maint reschedule`, or the item editor,
records the change with the date it takes effect. Rounds already closed keep
their labels. The open round is recalculated from the last completion under
the new rules, so changing 90 days to 60 can make it due, or overdue, at once.

Evolution shows the round's status: Starts 09/21 (listed early), Due (or
"Due 10/25" for dated rounds), Scheduling, In Progress, Completed or Skipped
once, Reopened, Resumed, Needed (a reopened as-needed round), or Overdue. Overdue rows are bold until the round is closed.

## Skipping, deferring and delaying

| Command | Applies to | Effect |
|---|---|---|
| `skip P-PLMB01 --log "not needed this year"` | P items | Closes the current round without doing it. Shows "Skipped" once, and the reason appears in Past Rounds. The next round follows as if it had been done. |
| `defer R011` | any item | Off the report until `resume`; a P item stops repeating. No date. |
| `delay R015 --until 04/15/27` | any item | Off the report until that date, then back by itself. For a P item, only the current round is held back. The date is required. |
| `resume R011` | deferred or delayed items | Back on the next report as "Resumed". |

A deferral or delay shows once ("Deferred" / "Delayed 04/15") on the report
covering the day it happened, then the item leaves the table. `maint list`
shows paused items in an "Off the report" section, so they aren't forgotten.

When a deferred P item is resumed, its open round carries on if that round's
deadline hasn't passed. Otherwise the schedule restarts from the resume date.
Either way, nothing comes back already overdue: a resumed or delayed round
always gets at least one report period before it counts as overdue.

## Correcting mistakes

`maint show ID` numbers the log entries, history events and enclosures.
`maint correct` changes or removes one of them:

```
maint correct Q003 log 10 --text "Living room run planned"
maint correct Q003 log 10 --date 10/12/26
maint correct Q003 log 10 --delete
maint correct P-HVAC01 event 3 --date 10/20/26          (e.g. the wrong completion date)
maint correct P-HVAC01 event 3 --result "Flame sensor cleaned"
maint correct R015 event 1 --until 05/01/27         (change a delay's return date)
maint correct R014 event 2 --delete                 (an accidental completion: the item reopens)
maint correct R011 origin --date 05/02/26
maint correct R006 enclosure 2 --title "Panel permit"  /  --pages 1-24  /  --delete
```

Every correction adds a "corrected" note to the item's history. These notes
are listed under Corrections in `show` and never affect the report. A removed
enclosure's file is moved to `enclosures/_removed/`, not deleted. Because the
next round is worked out from the history, correcting a completion date also
moves the next due date. Reports already issued keep their PDFs as printed.

## The task sheet

The top of the sheet is the same as before (Log, Comments, Next Steps), with
these additions:

- **P items:** a line under the title gives the schedule, the current round
  and its status. The log shows only this round's entries; a note says how
  many earlier ones were left off. A **Past Rounds** table lists the last six
  rounds with their completion date and result.
- **Related:** a line under the title lists the items it's linked to.
- **Procedure:** standing steps, one per line, printed with tick boxes and
  numbered through the whole procedure. A line `## Clean the filters` starts a
  block of steps under that heading. `## If needed: Replace a bulb` starts an
  optional block, whose heading prints with a "Not needed" box.
- **Reference:** standing notes such as part numbers, filter sizes and
  contractor contacts.
- **Enclosures:** numbered. Any PDF, PNG, JPG or Markdown (`.md`) file added
  during the period is printed behind the sheet (marked *attached*). Markdown
  is printed formatted (headings, lists, `- [ ]` tick boxes, tables, code),
  with a footer naming the item and the enclosure; an image it shows
  (`![](photo.jpg)`) must be attached to the same item; the `enclosures` setting, or
  the choice on the Reports page, can print all of them or none instead.
  Each enclosure also has its own **pages to print**: all (the default), a
  range such as `1-24` or `1-3,7` (PDFs only), or none, which keeps a long
  manual on file without printing it. An encrypted or invalid PDF is refused
  when you attach it. If one still can't be printed (a damaged file, say),
  the packet is built without enclosures and you get a warning.
- **Footer:** item, report date and "Page x of y", so loose pages can go back
  into a binder in order.

The summary page keeps its layout. If the tables outgrow it, they continue
on a "(continued)" summary page.

## Data folder

```
data/
  config.json              cadence, table sizes, sheet options (see below)
  items/Q003.json          one file per item
  reports/2026-10-04.json  notes box + what was printed
  reports/2026-10-18.pdf   each issued report
  enclosures/Q003/...      permits, receipts, photos
```

An item file holds:
- the title, origin date and schedule (P items only)
- comments and next steps (rewritten each period)
- procedure and reference (standing)
- enclosures
- consumables (P items) and related items, when there are any
- the **log** (what you write)
- the **history** (machine events: completed, renamed, status, ...)

**Safe writes.** Files are written atomically. Every change holds a lock
file (`.lock`), so the command line and the web page can't make interleaved
edits. A lock left behind by a program that stopped mid-change (a crash, or
the add-on restarting for an update) is cleared straight away.

**Version history.** Run `maint init --git` once. After that, every change is
committed to a git repository in the data folder, so any edit can be seen
and undone. `maint backup` pushes the history to a git remote, such as a NAS
or a private repository, so a copy lives off the Pi. The add-on can push it to
a private GitHub repository every day by itself (*Copy on GitHub* below).

**Reading the data from another program** (a home wiki, say): see "Reading
the data" in [addon/DOCS.md](addon/DOCS.md). In short, check `data_version` in
`config.json`, and read `export/status.json` for each item's current status
rather than working it out from the history.

**One copy of the data.** Once the add-on is running, the data folder on the
Pi is the real one. Point the command line at it (`--data` or
`HOUSEMAINT_DATA`, e.g. the Pi's Samba share) rather than keeping a second
copy on Windows.

**Hand edits.** Run `maint check` after editing files by hand. It lists every
problem with the file it's in: broken JSON, mismatched IDs, missing
enclosures, dates far in the future, and so on. `report` and `issue` run the
same check first and stop on errors. That stop is what the Home Assistant
automation will alert on.

**Data from the old system.** The current data was imported from the eight
LibreOffice summaries (05/29 to 10/04/2026) and the Q003 sheet. Each summary
is stored as an issued report with its printed rows and notes, and the
Reports page shows it as printed. Item history was rebuilt from the rows:
- a "Completed" or "Deferred" row became a completed or deferred event,
  dated to that summary, since the old pages don't give the exact day;
- a changed title became a rename, and an item listed again after
  "Completed" (R011) was reopened;
- an item first listed after its origin date got a `created` event, so it
  isn't listed on earlier reports;
- labels that can't be derived from the history (Attempted, Supplies,
  Quoted, Scheduled, Permitted, and "Updated" with no log entry behind it)
  are kept as `imported` events.

The engine reproduces every old summary from this.

## Web page

`maint serve` runs it at http://127.0.0.1:8099 (`--host 0.0.0.0` to reach it
from other machines). It needs Flask: `pip install -e ".[web]"` (or `poetry install --all-extras`). It has four
pages, with **New item** (or the `N` key) on all of them:

- **Overview**: the live version of the next report. Click a row to open the
  item in a side panel, where you can add log entries (Enter adds one),
  complete, skip, defer, delay or resume it, read its procedure, write
  this period's comments and next steps (Notes tab), attach files,
  and fix entries from the History tab. The pencil opens the **item editor**. **More → Link to another item** links
  two related items (R004 and the P-EXTR01 check it calls for, say): each lists
  the other under **Related**, a click opens it, and × removes the link. The
  New item form can link the new item to the one that's open. Links are
  recorded in both items' history but don't change the report.
- **Items**: every item, including closed ones and defects, with search (`/`)
  and filters. A defect's panel shows its severity and source and has **Close defect** instead of Complete.
- **Schedules**: every recurring task, with its rules, notice, last
  completion, current round and the next three rounds. **Edit** opens the item
  editor. A change of schedule takes effect on the date you choose. Rounds
  already done keep their history; the open round is recalculated from the last
  completion.
- **Reports**: edit the upcoming report's notes, choose which sheets and
  enclosures to print (they start at the settings), preview the PDF, issue it,
  and view issued reports. It also prints the **Defects report** (see *Defects*). A report date that passed without the report being
  issued is listed as **Missed** (the overview points it out too); it can
  still be previewed and issued. A late report prints the log as it stood on
  its date (later entries and attachments are left out), while comments, next
  steps and the other text are printed as they are now. From the command
  line, `maint report --date D` and `maint issue --date D` do the same. It also builds the **seasonal checklist**, a paper
  aid that isn't stored. Pick a season (the current one, or the next of that
  name), and you get a cover page with a tick box for every round of a
  scheduled ongoing task due in that season, then that task's sheet. A task
  due twice (a 30-day filter, say) gets two lines and two sheets. Dated rounds
  show "Due 11/04" and seasonal ones "By 12/20" (the season's end). As-needed
  and deferred tasks, rounds already overdue, and R/Q items are left out.

The **item editor** is one form, used for a new item and for changing any
existing one: title, type, origin date, severity and source, then the schedule,
then the instructions (procedure, reference and consumables). It shows only what
applies to the item's category. Save records only the fields that were edited
and returns to the page the editor was opened from. If something can't be saved,
the editor stays open and says why.

On a phone (where a scanned QR code lands) the rail becomes a bottom bar,
report rows take two lines, and the item panel fills the screen, with its More
menu rising from the bottom.

Under Home Assistant the page is served through ingress (see below). The
app takes its URL prefix from `X-Ingress-Path` and records who made each
change from Home Assistant's `X-Remote-User-*` headers. When run on its own,
set `HOUSEMAINT_USER` to record a name. Form posts from other sites are
refused.

## Home Assistant add-on

This repository is a Home Assistant add-on repository (`repository.yaml`):
add `https://github.com/mattkab2/housemaint` under **Settings → Apps →
Install app → ⋮ → Repositories** (the app store, not the Marketplace, which
holds integrations and cards).
`addon/` holds the add-on: `config.yaml`, the `Dockerfile`, pinned Python
libraries, docs (`DOCS.md`, shown on the add-on's Documentation tab),
`CHANGELOG.md` and icons. Home Assistant builds the image on the device from
the release tagged `v<version>`. Moving from the pre-1.3.0 local add-on:
`addon/DOCS.md`, "Moving from the local add-on".

- **Access**: a **Maintenance** sidebar entry, through ingress, so it uses
  Home Assistant's login. The add-on only answers Home Assistant's own proxy.
- **Data**: the add-on's config folder (`/addon_configs/<prefix>_housemaint`
  over Samba), included in backups and versioned with git. Files copied in or
  edited while the add-on is stopped are committed at the next start.
- **Start-up** (`housemaint/addon.py`): takes Home Assistant's time zone,
  prepares the data folder, upgrades it if an update needs that, serves the
  page with waitress, and logs what `maint check --compile` finds.
- **QR codes**: the `qr_link` option (`{id}` becomes the item ID, `{slug}`
  the add-on's slug) is printed as a QR code on each sheet. Scanning one opens that item in Home Assistant.
  The add-on copies the option into `config.json`, so reports printed from a
  PC match.
- **Copy on GitHub**: with the `backup_repo` option set, the add-on pushes the
  data folder, with its history, to that private repository daily at about
  03:00 (and at start-up if the last push is more than a day old), using a
  deploy key it makes and keeps in its private storage. The Reports page shows
  the key, the last push and any error, and has **Push now**. Before each push
  it refreshes `export/status.json`. Setup steps are in `addon/DOCS.md`.
- **Image checks**: the build runs `python -m housemaint.addon --self-test`,
  which compiles a report using every printed feature (including an enclosure
  and QR codes), opens every page, and checks that ssh and ssh-keygen are there. A TeX package or file missing from the
  image fails the build, not the first report.

## Consumables in Home Assistant

An ongoing task can list the consumables it replaces each time it's done
(item editor, "Consumables": one per line, `Name: part`, e.g.
`Furnace filter: 16x25x1 MERV 8`). The list prints on the task's sheet, and the
task is reported to Home Assistant over MQTT.

**Parts on their own seasons.** In a seasonal task, a consumable can be due
in only some of the task's seasons: add them after `@`. A spring-and-fall
filter task with a yearly water panel and a summer-only filter:

```
Main filter: 20x25x4 @ Spring, Fall
Water panel: Aprilaire #12 @ Fall
AUX filter: 16x20x1 @ Spring
```

Each round then lists only the parts due that season, on its sheet and in
the item panel. **Complete** shows a row per part: the parts due are set to
"Replaced" (on the completion date, or the date you give), and a due part
can be "Skipped this round" instead (it then waits for its next season). A
part that isn't due can be marked replaced early. Every due part must be
replaced or skipped before the round completes. **More → Record a
replacement** notes a part changed between rounds (a filter that clogged
early); it doesn't complete the round. Each part is also reported to Home
Assistant on its own (below). A part never replaced counts as due.

**Setup, once:** install the **Mosquitto broker** app from the app store,
start it, accept the MQTT integration Home Assistant then offers, and restart
this add-on. Its log shows "MQTT: connected". Without a broker the add-on
works as before and says so in the log. The `mqtt` option turns it off.

**Entities**, one device per task (named after it), for example for P-HVAC02:

| Entity | State |
|---|---|
| `sensor.housemaint_p_hvac02_remaining` | percent of life left: 100 just after a change, down to 0, where it stays until the next. On a dated schedule it reaches 0 on the due date; a seasonal task or part has a life of a year divided by its seasons (spring and fall: six months), so it can reach 0 before its season or have some left when the season comes |
| `sensor.housemaint_p_hvac02_next_due` | the due date (a seasonal task: the first day of its season) |
| `sensor.housemaint_p_hvac02_last_replaced` | the last completion (skipped rounds don't count) |
| `binary_sensor.housemaint_p_hvac02_due` | on from the due date until it's done |

The part of the name after `housemaint_` is the task's first ID, so it stays
the same if the task's type (and ID) changes later. The Remaining sensor
carries the whole state document below as attributes. If the add-on stops,
the entities show as unavailable. Data only flows out: completing a task is
still done in the add-on.

**For other apps** (mfdHome), every task's state is on
`housemaint/consumable/<key>/state` and all of them together on
`housemaint/consumables`, both retained JSON:

```json
{"updated": "2026-10-21",
 "tasks": [{"key": "p_hvac02", "task_id": "P-HVAC02", "title": "Replace Furnace Filter",
            "consumables": [{"name": "Furnace filter", "part": "16x25x1 MERV 8"}],
            "schedule": "Every 30 days", "last_replaced": "2026-10-05",
            "next_due": "2026-11-04", "days_remaining": 14, "days_overdue": 0,
            "percent_remaining": 47, "due": false, "paused": false}]}
```

`next_due`, `days_remaining` and `percent_remaining` are null for a deferred
task (`"paused": true`) or an as-needed one with nothing under way. A cancelled
task, or one whose consumables are removed, disappears (its entities are deleted).

A task whose parts have their own seasons also gets the same four entities
per part, on the task's device, named after the part: for "Main filter" on
P-HVAC02, `sensor.housemaint_p_hvac02_main_filter_remaining`, `_next_due`,
`_last_replaced` and `binary_sensor.housemaint_p_hvac02_main_filter_due`. The
part's state is on `housemaint/consumable/<key>_<part>/state`, and the task's
document lists them all under `"parts"` (with `name`, `part`, `seasons` and
the same timing fields as the task). The task's own Remaining is then its
lowest part's, and it is Due while any part is. Renaming a part replaces its
entities.
`housemaint/status` is `online` while the add-on runs.

## Commands

Install with `pip install -e .` (Python 3.11+), or for development
`poetry install --all-extras`, which also brings mypy and ruff. PDFs need `pdflatex`: TeX
Live on Linux, MiKTeX on Windows. Printing Markdown enclosures also needs
`lualatex` and the `markdown` package (see *LaTeX*). Run from the project folder, or point
`--data` / `HOUSEMAINT_DATA` at the data folder.

```
maint init [--git]                     create a data folder (optionally versioned)
maint check [--compile]                validate everything (and test-build the PDF)
maint list [--all] [--date D]          what the next report will show
maint show P-HVAC01                        full item, including next round and past rounds

maint new R "Gutter Downspout"          next free ID, origin today, logs "Item created"
maint new R "Leaky Faucet" --log "Drips about once a second"     first log entry instead
maint new P "Gutter Cleaning" --type EXTR --seasons Fa,Sp       (next free P-EXTRnn)
maint new P "Replace Furnace Filter" --type HVAC --every 90d --last-done 07/20/26
maint new P "Water Heater Flush" --type PLMB --annually 11/01
maint new P "Touch-up Painting" --type INTR --as-needed      (listed once you set its status)
maint new D "Cracked basement slab" --severity minor --source "Home inspection 05/2026"
maint defect D001 --severity major [--source TEXT]   change a defect's severity or source
maint retype P-INTR01 EXTR [--date D]   another type: a new ID, the old one still works
maint consumables P-HVAC02 "Furnace filter: 16x25x1 MERV 8"   what it replaces each time (reported to HA)
maint link R004 P-EXTR01 / maint unlink R004 P-EXTR01   related items list each other
maint reschedule P-EXTR01 --every 60d [--date D]   (from today or D on; keeps any notice unless --notice)
maint notice P-HVAC01 4w [--date D]          (0 for normal notice)

maint log Q003 "Trench route measured" [--date 10/12/26]
maint set P-EXTR01 procedure --file steps.txt   (fields: comments, next-steps, procedure, reference;
                                             text as an argument, --file, or "-" for stdin)
maint status P-HVAC01 scheduling            P items: scheduling | in-progress
maint complete P-HVAC01 --log "Flame sensor cleaned"   (for P items the text is also the round's result)
maint cancel R011 / maint reopen R011   (reopen shows as "Reopened")
maint skip P-PLMB01 [--log reason]          close this round without doing it
maint complete P-HVAC02 --part "Main filter=2026-11-07" --part "AUX filter=skipped"
                                            parts with their own seasons: what was replaced, when
maint replaced P-HVAC02 "Main filter"       a part changed between rounds
maint defer R011 / maint delay R015 --until 04/15/27 / maint resume R011
maint close D001 [--log "Mason sealed it"]  close a defect (the note prints on the Defects report)
maint correct ID log|event|origin|enclosure [N] ...   see "Correcting mistakes"
maint rename R006 "Kitchen Circuit Upgrade"
maint enclose R006 permit.pdf --title "Electrical permit" [--pages all|none|1-24]
maint note "Bike rack mounted in the garage"        adds to the next report's notes box
maint note "  - Wall cleat added"                 (two spaces = sub-bullet)

maint report [--date D] [--sheets all|changed|none] [--enclosures new|all|none] [--tex]   preview only
maint issue  [--date D] [...same options]   saves the PDF in reports/ and starts the next period
maint defects [--all] [--enclosures none|all] [--tex]   the Defects report (not stored)
maint backup                            push the git history to its remote
maint serve [--host H] [--port 8099]    run the web page
```

Set `HOUSEMAINT_USER` to have command-line changes record who made them.

Dates accept `2026-10-12`, `10/12/26` or `today`. In comments, next steps,
reference and notes, a blank line starts a new paragraph, and lines starting
with `- ` become bullets (indent two spaces per level). In a procedure, each
line is one step and `## ` starts a block (see *The task sheet*).

### config.json

| Key | Default | Meaning |
|---|---|---|
| `report_anchor`, `report_interval_days` | 2026-10-04, 14 | report cadence |
| `summary_rows` | R 15, Q 11, P 13 | minimum rows per summary table |
| `sheets` | changed | which items get a sheet: changed (not "No Change"), all, none; the add-on sets it from its options |
| `sheet_past_rounds` | 6 | rounds listed on a P item's sheet |
| `enclosures` | new | which enclosures print behind the sheets: new (added during the period), all (up to the report date), none; the add-on sets it from its options |
| `git_commit` | true | commit each change when the folder is a git repo |

## LaTeX

The packet uses `pdflatex` with these packages: geometry, fontenc,
mathptmx, helvet, xcolor (colortbl), array, tabularx, longtable, pdflscape
and pdfpages. All of them come from TeX Live's base, latex-recommended and
fonts-recommended sets. The template is
`src/housemaint/templates/packet.tex`.

A Markdown enclosure is built on its own with `lualatex` and the `markdown`
package (which parses the file, unchanged, in Lua; it also needs parskip and
adjustbox), from `templates/markdown.tex`, and the PDF is printed like any
other. These come from TeX Live's luatex and latex-extra sets. The templates
use Jinja2 with `<< >>`, `<% %>` and `<# #>` delimiters so they don't clash
with LaTeX braces.

## Tests

`poetry run python -m unittest discover -s tests` (or plain `python -m
unittest discover -s tests` with the package installed). They cover:
- season boundaries and all four schedule types, including early notice
- the Evolution, overdue and round-history rules
- skipping, deferring, delaying and resuming
- corrections, and schedule changes that keep past rounds intact
- the web page: every page, each form, ingress prefixes and the signed-in user
- summary pagination
- locking, git versioning and the checker
- printing enclosures and the fallback when one is broken
- links between items, and the page at phone width
- an exact reproduction of every old summary from an imported history
- Copy on GitHub (with a local repository standing in) and export/status.json
- updates: upgrading frozen data folders in every past format, and the
  printout against stored copies (see below)

The frozen folders in `tests/fixtures/` are a made-up house with the shape
of a real one, so the repository holds no real household data.

## Updating

An update replaces the program; the data folder stays where it is. What
keeps an update safe:

- **Issued reports don't change.** Their PDFs are stored when issued, so a
  new layout only affects reports issued after the update.
- **New settings take their defaults.** `config.json` only holds what
  you've changed.
- **The data format is versioned.** `config.json` records it as
  `data_version`. If an update stores things differently, it upgrades the
  folder on its first start, after copying it to `.snapshots/` (the newest
  three are kept). An interrupted upgrade carries on at the next start.
- **No silent downgrades.** Older code refuses to start on data a newer
  version has upgraded, rather than quietly dropping what it doesn't
  understand. To roll back, restore the backup taken before the update.
  Home Assistant offers one on its update dialog; keep that ticked.
- The version and data format show at the bottom of the web page's rail
  and in `maint --version`.

**Making a release** (for whoever changes the code):
1. Run the tests. `tests/test_upgrade.py` upgrades the frozen folders in
   `tests/fixtures/` (one per past data format, all made up) and compares
   the listings and LaTeX for fixed dates with `tests/golden/`.
2. If the printout changed on purpose, run
   `poetry run python tests/test_upgrade.py --update-golden` and review
   the diff in `tests/golden/` before committing it.
3. If the stored format changed, raise `DATA_VERSION` in
   `src/housemaint/migrate.py`, add the migration (rules in that file), and
   add a test that upgrades the existing fixtures. Freeze a fixture of the
   new format next to them.
4. Raise the version in `pyproject.toml`, `src/housemaint/__init__.py`,
   `addon/config.yaml` and the Dockerfile's `BUILD_VERSION` default (tests
   check that they match) and add an `addon/CHANGELOG.md` entry.
5. Commit, tag `vX.Y.Z`, and push the commit and the tag together. Home
   Assistant offers the update after **⋮ → Check for updates** in the app
   store; the tag must be on GitHub before anyone updates, since the image is
   built from it.

## Roadmap

See [docs/roadmap.md](docs/roadmap.md): what's next, what's deferred and what
was decided against.

