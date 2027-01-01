# House Maintenance

Tracks the house's corrective (R), proactive (Q) and ongoing (P) maintenance
and prints the biweekly report: a summary page plus one tracking sheet per
item. Open it from **Maintenance** in the sidebar.

## Where the data is

Everything lives in the add-on's config folder: `/addon_configs/<prefix>_housemaint`
over Samba (the prefix is eight letters and digits Home Assistant derives from
the repository's address; the folder is the only one ending in `_housemaint`). It is included in Home Assistant's backups. The command line
(`maint --data <that folder>`) works on it from another computer too.

The folder is versioned with git: every change is committed, including files
copied in or edited by hand while the add-on was stopped (they're committed at
the next start).

## Moving from the local add-on

Before 1.3.0 the add-on was installed by copying a folder to the `/addons`
share (slug `local_housemaint`). Installed from GitHub it is a new add-on with
its own, empty data folder. To move the data across:

1. **Settings → System → Backups**: make a full backup. In the old add-on,
   Reports page, **Copy on GitHub**: press **Push now** if it's set up.
2. **Settings → Apps → Install app → ⋮ → Repositories → Add**: enter
   `https://github.com/mattkab2/housemaint`. (Not **Settings → Marketplace**:
   that holds integrations and cards, not apps.) Install **House Maintenance**
   from it. **Don't start it yet.**
3. Stop the old add-on (the one marked local). The two must never run at
   once: they would share MQTT topics.
4. Over Samba, open `addon_configs`. Copy **everything** in `local_housemaint`,
   including the hidden `.git` folder (Windows: View → Show → Hidden items;
   macOS: Cmd+Shift+.), into the new folder ending in `_housemaint`, which the
   install created. Replace anything already there.
5. New add-on, **Configuration** tab: set **backup_repo** to the old add-on's
   value, and any other option you had changed. Leave **qr_link** at its
   default.
6. Start it and read the **Log** tab: it names the data folder, the QR link
   (with the new slug) and the check result. Open **Maintenance** in the
   sidebar and check the items are all there.
7. Copy on GitHub: the new add-on made a new deploy key (Reports page). On
   GitHub, in the copy's repository, **Settings → Deploy keys**: add it with
   **Allow write access**, and delete the old key. Press **Push now**.
8. MQTT entities keep their IDs; check one updates (Settings → Devices &
   services → MQTT).
9. Uninstall the old add-on. If it offers to delete its data, leave that
   unticked until you're sure of the new one. Then delete the `housemaint`
   folder from the `addons` share, so the local add-on doesn't come back.

QR codes printed before the move point at the old address. Issuing a report
with **Sheets: all** on the Reports page reprints every sheet with the new
link.

## Item IDs

Repairs and improvements are R001, Q001, ... Ongoing tasks carry their type:
P-HVAC01, P-PLMB01, ... (APPL appliances, ELEC electrical, EXTR exterior, HVAC
heating and cooling, INTR interior, PLMB plumbing, SAFE safety, YARD yard).
Change a task's type in the item editor; it gets a new ID, and the old one
(including on printed QR codes) still finds it.

## Editing items and procedures

The pencil at the top of an item's panel, **Edit** on the Schedules page and
**New item** open the same form. Save records only what you edited.

A procedure has one step per line. A line that starts with `##` is a heading:

```
Switch the hood off and let it cool.
## Clean the filters
Soak in hot soapy water, rinse and drip dry.
## If needed: Replace a bulb
Turn off the circuit breaker.
Swap the bulb and turn the breaker back on.
## Finish
Refit the filters.
```

Steps are numbered through the whole procedure, here 1 to 5. On the sheet, a
block that starts with "If needed" has a "Not needed" box beside its heading.
A block runs until the next heading, so give the steps after an optional block
a heading of their own.

## Related items

**More → Link to another item** in an item's panel links two related items,
for example a repair and the recurring check it calls for. Each lists the
other under **Related** (a tap opens it) and on its printed sheet. The New
item form can link a new item to the one that's open. Links don't change
the report.

## On a phone

Scanning a sheet's QR code opens the item full screen. The page is laid out
for phone width: navigation along the bottom, report rows on two lines, and
the item's More menu rising from the bottom.

## Seasonal checklist

The Reports page builds a seasonal checklist on request: a cover page listing
every scheduled ongoing task due in the chosen season, then each one's sheet.
It's a paper aid, so nothing is stored.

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

**Parts replaced only if needed.** A consumable that isn't changed every time,
such as a spare bulb in a cleaning task, is marked with `@ if needed`, on any
kind of schedule:

```
Bulb: G9 40 W @ if needed
```

It is never due. Doing the task doesn't count as replacing it: **Complete**
lists it as "Not replaced", and you change that when you did replace it.
Record a replacement works too. The sheet lists it with "(if needed)". In Home
Assistant it has only a Last replaced entity, because it has no due date or
life. If all of a task's consumables are like this, so does the task itself.

**Setup, once:** install the **Mosquitto broker** app from the app store,
start it, and accept the MQTT integration Home Assistant then offers. Within a
minute this add-on's log shows "MQTT: connected". Until there's a broker, the
add-on works as before, checks for one every minute, and says in the log why
it has none. The `mqtt` option turns it off.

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

A task with a part that has its own seasons or is replaced only if needed also
gets the same four entities per part, on the task's device, named after the part: for "Main filter" on
P-HVAC02, `sensor.housemaint_p_hvac02_main_filter_remaining`, `_next_due`,
`_last_replaced` and `binary_sensor.housemaint_p_hvac02_main_filter_due`. The
part's state is on `housemaint/consumable/<key>_<part>/state`, and the task's
document lists them all under `"parts"` (with `name`, `part`, `seasons` and
the same timing fields as the task). The task's own Remaining is then its
lowest part's, and it is Due while any part is. A part replaced only if needed
has `"if_needed": true` and null timing fields, and only its
`_last_replaced` entity exists. The same goes for a task whose parts are all
like that; its `last_replaced` is then the latest of theirs. Renaming a part replaces its
entities.
`housemaint/status` is `online` while the add-on runs.

## Options

- **qr_link**: the link printed as a QR code on each sheet; `{id}` becomes the
  item's ID. Scanning it opens that item in Home Assistant. Leave it empty for
  no QR codes. The default assumes Home Assistant is at
  `http://homeassistant.local`; use the address your phone uses.
- **sheets**: which items get a tracking sheet in the PDF. `changed` (the
  default) leaves out items marked "No Change"; they're still on the summary
  page. `all` prints every item's sheet; `none` prints the summary page only.
- **enclosures**: which enclosures (PDFs, photos and Markdown files attached to an item) are
  printed behind its sheet. `new` (the default) prints those added since the
  last report; `all` prints every one added up to the report date; `none`
  prints none. An enclosure's own **Pages to print** (on the item's Files tab)
  can limit it to some pages or none. Other files are only listed on the sheet. The Reports page
  starts at this choice and can change it for one report.
- **git_history**: keep the git history of the data folder (on by default).
- **mqtt**: report consumables to Home Assistant when the Mosquitto broker app is
  installed (on by default).
- **backup_repo**: a private GitHub repository to copy the data folder to every
  day, as its SSH address (`git@github.com:<you>/house-data.git`). Empty (the
  default) for no copy. It needs `git_history`. See *Copy on GitHub*.

## Copy on GitHub

The add-on can push the data folder, with its whole history, to a private
GitHub repository once a day (at about 03:00), so other programs (a home wiki,
say) can read it there. Everything in the folder goes: items, reports and
their PDFs, enclosures (scans, photos), `config.json` and `export/`. Data only
flows out: the add-on never pulls, merges or overwrites anything on GitHub.

**Setup, once:**

1. On GitHub, create a **private** repository (e.g. `house-data`) and leave it
   **empty**: no README, .gitignore or licence. Use a new repository, never
   the add-on's code repository.
2. In the add-on's Configuration tab, set **backup_repo** to its SSH address,
   `git@github.com:<you>/house-data.git`, save, and restart the add-on.
3. The add-on makes its own key the first time. Open **Reports** in the
   Maintenance page: the **Copy on GitHub** panel shows it (it's also in the
   log). Click **Copy key**.
4. On GitHub, open the repository's **Settings → Deploy keys → Add deploy key**,
   paste the key, tick **Allow write access**, and add it.
5. Back on the Reports page, click **Push now**. The first push carries every
   attachment, so it can take a few minutes; reload the page to see "Last
   pushed" and any error. The log says what happened too.

The key lives in the add-on's private storage, never in the data folder (which
is what gets pushed), and only works for that one repository. GitHub's server
keys are built in, so the add-on only ever sends the data to the real GitHub.

**When it fails**, the panel and the log say why, and it tries again at the
next daily push. The usual reasons:

- *Permission denied*: the deploy key isn't added, or *Allow write access*
  wasn't ticked.
- *Repository not found*: `backup_repo` is mistyped, or the key was added to
  another repository.
- *Rejected*: the repository has commits the add-on doesn't have, usually a
  README GitHub created. Delete the repository, create it again empty, and add
  the deploy key again (a new repository needs it added again).
- *Files over 100 MB*: GitHub refuses them, and the message names the file.
  The page can't attach files that large, but one copied in over Samba could be.

At start-up the add-on pushes if the last successful push was more than a day
ago. A scheduled push with nothing new since the last one is skipped.

## Reading the data

What a program reading the GitHub copy can rely on. It's the branch `main`.

```
config.json                each setting, and data_version
items/<ID>.json            one file per item (R001, Q001, P-HVAC01, D001, ...)
reports/<date>.json        one per report: notes box, issue time, rows printed
reports/<date>.pdf         each issued report as printed
enclosures/<ID>/<file>     files attached to an item; enclosures/_removed/ holds detached ones
export/status.json         each item's current status (the easy way in, below)
```

**Check `data_version` first.** `config.json` carries `data_version`
(currently 7). A reader should refuse a folder whose `data_version` is newer
than the one it was written for: the format may have changed in a way it
can't see. Older versions are upgraded by the add-on when it starts, so the
copy is always at the add-on's version.

**export/status.json** is written by the add-on before each push. Use it
rather than working status out from the history, which takes the add-on's
rules. It has nothing that changes from day to day, such as days remaining, so
work those out from `next_due`.

```json
{"export_version": 1, "data_version": 7,
 "items": [{"id": "P-HVAC02", "former_ids": ["P002"], "category": "P",
            "type": "HVAC", "title": "Replace Furnace Filter", "origin": "2026-03-01",
            "status": "open", "status_since": null, "delayed_until": null,
            "schedule": "Every 30 days", "round": "Due 11/04/2026",
            "round_status": "scheduling", "next_due": "2026-11-04",
            "last_done": "2026-10-05", "related": ["R004"],
            "consumables": [{"name": "Furnace filter", "part": "16x25x1 MERV 8"}]}]}
```

- `status`: `open`, `completed`, `cancelled`, `deferred` (off the report until
  resumed) or `delayed` (until `delayed_until`); `status_since` is when that
  happened. An ongoing (P) task stays `open` between rounds. A defect
  (`category` `D`) is `open` or `closed`.
- `severity` (`hazard`, `major` or `minor`) and `source` (free text, may be
  empty): defects only.
- `round`, `round_status` (`scheduling`, `in_progress` or null) and `next_due`
  are for ongoing tasks: the current round and the day it's due by (for a
  seasonal task, the season's last day). `next_due` is null for an as-needed
  task and while deferred. A `next_due` in the past means overdue.
- `last_done`: the last completion (for a P task, of a round; skipped rounds
  don't count).
- `parts`: only for a task with a consumable that has its own seasons or is replaced only
  if needed (`"if_needed": true`, never due),
  one entry per consumable: `name`, `part`, `seasons`, `last_replaced` and
  `next_due` (the round's due date, or the last day of the season it's next due in; null while
  deferred).
- `export_version` goes up only if a field changes meaning or is removed;
  new fields may appear at any time.

**items/<ID>.json** holds what was entered: `id`, `title`, `origin`
(YYYY-MM-DD or null), `schedule` (P items: `{"type": "seasonal", "seasons":
[...]}`, `{"type": "interval", "every": 90, "unit": "days"}`, `{"type":
"annual", "month": 4, "day": 1}` or `{"type": "as_needed"}`, plus
`notice_days` when set), the text sections `comments`, `next_steps`,
`procedure` and `reference`, `enclosures` (`title`, `file` under
`enclosures/`, `added`, and `pages` to print, `none` or a range such as
`1-24`, only when not all), `consumables` and `related` (only when there are
any), `severity` and `source` (defects only), `log` (`date`, `entry`, `by`) and `history`: machine events (`date`,
`event`, and the event's own fields), such as `completed`, `deferred`,
`renamed` or `renumbered`. Current status is not stored; it's worked out from
the history, which is what `export/status.json` saves you doing.

**IDs can change.** When an ongoing task moves to another type, its ID
changes (P-INTR01 becomes P-EXTR02): the file is renamed, its enclosure folder
moves, and links in other items follow. The item's history gets a
`renumbered` event with the old ID (`{"event": "renumbered", "from":
"P-INTR01"}`), and `former_ids` in `export/status.json` lists every old ID.
Keep links on the reader's side keyed in a way that survives this, or look
old IDs up in `former_ids`.

## Updating

Keep **Back up before updating** ticked in Home Assistant's update dialog. If
an update changes how data is stored, the add-on upgrades the folder on its
first start, after copying it to `.snapshots/`. The log shows what it did. An
older version refuses to start on upgraded data; restore the backup instead.

## Log

The log shows the time zone in use, the data folder, and what `maint check`
finds at each start, including whether the next report compiles.
