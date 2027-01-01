# Changelog

## 1.9.0

- **Consumables replaced only if needed.** Write `@ if needed` after a
  consumable, e.g. `Bulb: G9 40 W @ if needed`, when it isn't changed every time
  the task is done. It works on every kind of schedule. Before, such a bulb was
  reported to Home Assistant as new after every cleaning.
  - Complete lists it as "Not replaced"; change that when you did replace it, or
    use More → Record a replacement.
  - The sheet lists it with "(if needed)".
  - Home Assistant gets its real last-replaced date and no due date or life, so
    it has only a Last replaced entity. A task whose consumables are all like
    this has only that entity too; its Remaining, Next due and Due are removed.
  - The other consumables of such a task are tracked one by one, as those with
    their own seasons already were, and get entities of their own.
- Tasks that don't use it print and report as before.
- Data format 8. The upgrade changes nothing in the data folder except the
  format number (the folder is copied to `.snapshots/` first, as always).
  Afterwards older versions refuse to run on it, so restore the backup taken
  before updating if you roll back.

## 1.8.0

- **One item editor.** New item, the pencil at the top of an item's panel and
  Edit on the Schedules page all open the same form, with the same groups in
  the same order: title, type, origin, severity and source; schedule;
  instructions (procedure, reference, consumables). It replaces the separate
  dialogs for renaming, the origin date and a defect's severity. A new item can
  now be given its instructions when it's created.
  - One Save makes one entry in the data folder's git history, and only the
    fields you edited are recorded. "Takes effect on" appears only when the
    schedule was changed, and applies only to the schedule.
  - If something can't be saved, the editor stays open with the reason and
    everything you typed. Cancel and Esc ask before discarding edits.
  - Saving returns you to the page you opened the editor from.
- **Procedures in blocks.** A line such as `## Clean the filters` in a
  procedure starts a block of steps under that heading, and
  `## If needed: Replace a bulb` starts an optional one. On the sheet the
  heading has no tick box, and an optional block has a "Not needed" box. Steps
  are now numbered through the whole procedure, beside their tick boxes, so a
  step can refer to another by number.
- **Procedure tab** in the item panel: the procedure, the reference (web
  addresses are links) and the consumables, to read rather than edit. The Notes
  tab keeps the comments and next steps, which change each period.
- Fixed: the check at start-up could report `lock file present (0 s old)` as an
  error, and skip its test build of the next report, because the app itself was
  saving at that moment. The check now waits for a change in progress to finish.
- The data format doesn't change. Existing procedures print as before, apart
  from the step numbers.

## 1.7.0

- **One Save on the Notes tab** for comments, next steps, procedure and
  reference. Before, each had its own button, and saving one lost unsaved
  edits to the others. Only the fields you edited are written. The browser
  asks before you leave the page with unsaved edits.
- **A PDF that can't be printed is refused when it's attached** (encrypted or
  password-protected, or not a PDF at all), with the reason. Before, it was
  found only when the report was built, which then left out every enclosure.
  Save the file again without protection and attach that copy.
- **Pages to print, per enclosure**: all (the default), a range such as
  `1-24` or `1-3,7`, or none, which keeps the file but never prints it. Set
  it when attaching or with the pencil on the Files tab, or with `--pages` on
  `maint enclose` and `maint correct ID enclosure N`. A range is for PDFs
  only and can't go past the last page. The sheet's enclosure list shows it.
- Data format 7. The upgrade changes nothing in the data folder except the
  format number (the folder is copied to `.snapshots/` first, as always).
  Afterwards older versions refuse to run on it, so restore the backup taken
  before updating if you roll back. The report prints exactly as before
  until you choose pages.

## 1.6.0

- **Defects**: a new kind of item, D001, D002, ..., for known problems that
  aren't being worked on (from an inspection, noticed, or reported by a
  contractor). Each has a severity (hazard, major or minor) and an optional
  source. Defects are never on the biweekly report; they're only closed (with
  an optional note) or reopened.
- **Defects report** on the Reports page (and `maint defects`): every open
  defect, most serious first, then each one's sheet; optionally the closed
  ones and the enclosures too. Built on request, not stored.
- New item has a Defect choice; the item panel shows and edits severity and
  source; the Items page can filter on defects.
- `export/status.json` lists defects with `severity` and `source`; their
  status is `open` or `closed`.
- Data format 6. The upgrade changes nothing in the data folder (it's copied
  to `.snapshots/` first, as always); after it, older versions refuse to run
  on it, so restore the backup taken before updating if you roll back. The
  biweekly report prints exactly as before.

## 1.5.0

- **Remaining counts down a consumable's life** on seasonal tasks: a year
  divided by the number of seasons it's done in (spring and fall: six
  months; one season: a year), from its last replacement. A part replaced
  off-cycle can therefore reach 0% before its season comes round (it stays
  at 0% until replaced), or still have life left when it does. When a part
  is due (Next due, Due, the rounds) still follows the seasons.
- Tasks on an interval or an annual date are unchanged: their Remaining
  already counted down from the last change to the due date.
- No change to the data folder.

## 1.4.0

- **Consumables on their own seasons**: in a seasonal task, a consumable can
  be due in only some of its seasons (`Water panel: Aprilaire #12 @ Fall` in
  a spring-and-fall filter task). Each round lists only the parts due then.
- **Complete** shows a row per part: replaced (with its own date), skipped
  this round, or replaced early when it isn't due. Every due part must be
  replaced or skipped. **More → Record a replacement** notes a part changed
  between rounds. The command line has `maint complete --part NAME=DATE` and
  `maint replaced`.
- Home Assistant gets Remaining, Next due, Last replaced and Due entities for
  each such part, on the task's device; the task's own entities stay, with
  Remaining now its lowest part's. `export/status.json` lists the parts too.
- Data format 5. The upgrade changes nothing in the data folder (it's copied
  to `.snapshots/` first, as always); after it, older versions refuse to run
  on it, so restore the backup taken before updating if you roll back.
  Tasks without part seasons work and print exactly as before.

## 1.3.0

- **Installed from GitHub**: this repository is now a Home Assistant add-on
  repository. Add `https://github.com/mattkab2/housemaint` in the add-on
  store, and updates arrive through **Check for updates** like any other
  add-on. Home Assistant builds the image on the device from the tagged
  release; there is no add-on folder to copy to `/addons` any more.
- The add-on's slug changes from `local_housemaint` to `<prefix>_housemaint`
  (the prefix comes from the repository's address), so it is a new add-on with
  a new, empty data folder. **Moving from the local add-on** in the
  Documentation tab gives the steps: copy the data folder across, set the
  options, and add the new deploy key on GitHub. QR codes on sheets printed
  before the move open the old address and no longer work.
- The `qr_link` option's default is
  `http://homeassistant.local/hassio/ingress/{slug}/item/{id}`: the add-on fills
  in `{slug}` with its own slug at start-up. If Home Assistant can't tell it,
  sheets print without QR codes rather than with a wrong link.
- MQTT entities keep their IDs, so Home Assistant automations and other apps
  reading them carry on unchanged.

## 1.2.0

- **Copy on GitHub**: with the new `backup_repo` option (the SSH address of an
  empty private repository), the add-on pushes the data folder, with its whole
  history, to that repository's `main` branch once a day at about 03:00, and at
  start-up if the last push is more than a day old. It never pulls, merges or
  forces. It authenticates with a deploy key it makes on first start and keeps
  in its private storage, never in the data folder. Setup is in the
  Documentation tab.
- The Reports page has a **Copy on GitHub** panel: the repository, the last
  push, the last error in plain words, the deploy key with a Copy button, and
  **Push now**.
- `export/status.json` in the data folder: each item's current status (open,
  closed, deferred or delayed, its round, next due and last done dates, former
  IDs, links and consumables), worked out by the add-on before each push so a
  program reading the copy doesn't have to. The data format is unchanged (4);
  "Reading the data" in the Documentation tab describes the layout.
- The add-on image adds the SSH client, and its build checks it's there.

## 1.1.1

- A new repair or improvement (R/Q) always starts with a log entry: the one
  given when it's created, or "Item created". The New item dialog shows the
  first log entry field instead of hiding it, and `maint new --log` sets it.
  Recurring (P) tasks can still take a first entry but get no default, since
  their log belongs to the current round. Existing items are unchanged.
- Fixed: on a phone, the New item dialog was wider than the screen, cutting
  off the R/Q/P choice and the Create button.

## 1.1.0

- The Reports page has a choice of which enclosures to print behind the
  sheets: new ones only (added since the last report, as before), all, or
  none. It starts at the new **enclosures** add-on option (default `new`).
- Preview PDF now uses the sheets and enclosures chosen on the Reports page,
  so the preview matches what Issue stores. Both drop-downs start at the
  add-on options instead of "as in settings".
- Markdown (`.md`) enclosures print formatted behind the sheet: headings,
  lists, tick boxes (`- [ ]`), tables, code and images attached to the same
  item, with a footer naming the item and enclosure. The file is used as is;
  the LaTeX `markdown` package renders it with LuaLaTeX, which makes the
  add-on image about 350 MB larger. On the web page a Markdown file opens as
  text, and `maint check` warns about one that isn't UTF-8.
- Command line: `--enclosures new|all|none` replaces `--no-enclosures`. The
  `print_new_enclosures` setting is replaced by `enclosures`; an old `false`
  still means none.

## 1.0.0 (data format 4)
- Official release as a private Git repository

## 0.6.0 (data format 4)

- Links between related items: **More → Link to another item** in the item
  panel, or `maint link` / `maint unlink`. Each item lists the other under
  Related (on the page and on its printed sheet); the New item dialog can link
  the new item to the open one. Links follow a task whose ID changes, are
  recorded in both histories, don't change the report, and `maint check`
  flags one-sided or broken ones.
- Phone layout for the overview and the item panel: bottom navigation, two-line
  report rows, a full-screen panel that scrolls as one, the More menu as a
  bottom sheet, larger touch targets, and no zoom when a field is tapped.
- Fixed: choosing a dialog from the More menu left the menu open behind it.
- The test data is now a made-up house with the same history, so the
  repository holds no real household data.

## 0.5.1

- Fixed: the add-on looked for the MQTT broker only when it started, so if it
  started before the Mosquitto app (after a reboot, or with Mosquitto installed
  later) it never sent consumable status. It now asks every minute until the
  broker is there, and the log says why there's none yet.

## 0.5.0 (data format 3)

- Ongoing tasks can list the consumables they replace (`Name: part`, in the
  Schedules editor or `maint consumables`); they print on the task's sheet.
- Those tasks are reported to Home Assistant over MQTT when the Mosquitto broker
  app is installed: percent of the interval remaining (stops at 0), next due,
  last replaced and a Due flag, one device per task, plus a JSON summary on
  `housemaint/consumables` for other apps. One-way; the `mqtt` option turns it off.

## 0.4.0

- Missed reports: a report date that passed without the report being issued
  shows as "Missed" on the Reports page (and on the overview), and can still be
  previewed and issued. Sheets print only the log entries and attachments
  dated up to the report's date; the text sections are as they are now.

## 0.3.0

- Seasonal checklist on the Reports page: choose a season, get a cover page
  with a tick box for every scheduled ongoing task due then, followed by each
  task's sheet (one per due date). Built on request and not stored.

## 0.2.1

- Fixed: saving a log entry, comments or next steps (or any other form in an
  item's panel) loaded a second copy of Home Assistant inside the add-on's
  page. The page now returns to itself under the add-on's ingress address.

## 0.2.0 (data format 2)

- Ongoing tasks are numbered within a type: P-HVAC01, P-PLMB01, ... The types
  are APPL, ELEC, EXTR, HVAC, INTR, PLMB, SAFE and YARD. On its first start the
  add-on renames the existing tasks (the log lists each one), guessing the type
  from the title; old IDs, including printed QR codes, still find them.
- New ongoing tasks need a type; the Schedules editor (or `maint retype`)
  moves a task to another type.
- The ongoing table on the summary page sorts by ID, so each type's tasks sit
  together; its ID column is wider.

## 0.1.1

- Reports leave out the sheets of items marked "No Change"; they still appear
  on the summary page. The add-on's new **sheets** option chooses between
  changed items only (the default), all items, or the summary page only.

## 0.1.0 (not yet released)

First version, replacing the LibreOffice documents.
- Corrective (R), proactive (Q) and ongoing (P) items. Ongoing items repeat
  by season, interval, yearly date or as needed.
- Biweekly LaTeX report: summary page plus one sheet per item.
- Command line (`maint`) and web page (overview, items, schedules, reports).
- Imported history: the eight LibreOffice summaries (05/29-10/04/2026) and
  every item sheet.
- Data format 1, with automatic upgrades for later formats.
- Home Assistant add-on (local): ingress, data in the add-on's config folder
  with git history, QR codes on sheets linking to each item.
