# Roadmap

Done through 1.7.0: the core (data format, rules, LaTeX packet, CLI,
checks, versioning), the web page, the Home Assistant add-on (installed
from this repository), seasonal checklists, backdated reports, consumables
over MQTT with per-part seasons and life, links between items, the phone
layout, Markdown enclosures, the Copy on GitHub with `export/status.json`,
defects (D items) with the Defects report, one Save for an item's notes,
PDFs checked when attached, pages to print per enclosure, and made-up test data so the
repository can be shared. Details are in
[addon/CHANGELOG.md](../addon/CHANGELOG.md).

## Next

A maintainability pass (less code, comments current) follows each release;
1.7.0's was done 2026-12-24.

- **Bug: the start-up check can trip over the app's own lock** (seen
  2026-12-27 on 1.7.0). `addon.log_checks` runs in its own thread while the
  start-up push refreshes `export/status.json`, so it can log
  `ERROR .lock: lock file present (0 s old)`. The data is fine, but any
  error also makes the check skip its test build of the next report. Have
  the start-up check wait for the lock to clear, or run it before the push
  thread starts.

- **One item editor** (owner, 2026-12-30). Editing depends on where you
  start: the New item form has no procedure, reference or consumables; the
  Schedules editor has those plus type and schedule, but no title; the Notes
  tab edits procedure and reference again, beside per-period text; title,
  origin, and a defect's severity and source each have a dialog of their own.
  Only the Notes tab warns about unsaved edits, and saving on Schedules
  leaves the item you came from.
  *Recommended:* one dialog, opened by New item, an Edit button on the item's
  panel, and Edit on Schedules. Same groups in the same order everywhere,
  hiding those that don't apply to the category: basics (title, type, origin,
  severity, source), schedule, instructions (procedure, reference,
  consumables). Ask "Takes effect on" only when the schedule changed. One
  Save, one commit, only changed fields recorded; warn before discarding
  edits; return to the page it was opened from. The Notes tab keeps only
  comments and next steps, the text that changes each period. The rename,
  origin and defect dialogs go away.
- **Procedures in blocks, some optional** (owner, 2026-12-30). A procedure is
  a flat list of steps: a heading typed into it prints with its own tick box,
  and typed step numbers are dropped, so "after step 5" points at nothing.
  Work that belongs together (clean the filters; replace a bulb if one is
  out) shouldn't have to be split into separate tasks.
  *Recommended:* keep one text field and add two line forms: `## Heading`
  starts a block, `## If needed: Heading` an optional one. On the sheet,
  headings print bold without a tick box, steps are numbered through the
  whole procedure beside their boxes, and an optional block gets a "not
  needed" box. Existing procedures print as before apart from the numbers,
  and the data format doesn't change. Give the panel a Procedure tab showing
  the same blocks read-only, with the reference (web addresses as links) and
  consumables under it; today they can only be read in an edit box.

## Proposed

Suggested 2026-12-30, not yet agreed.

- **Consumables replaced only if needed.** Every consumable on an interval,
  yearly or as-needed task counts as replaced each time the task is done, so
  a spare bulb is reported to Home Assistant as new after every cleaning.
  Record a replacement doesn't correct that: only the parts of seasonal tasks
  are tracked one by one.
  *Recommended:* extend the `@` form: `Bulb: G9 40 W @ if needed`. Complete
  lists the task's consumables on every kind of schedule, with these set to
  "Not replaced". Home Assistant gets their real last-replaced date and no
  due date or life. Changes the data format, so it needs a migration check.
  Goes well with optional blocks.
- **New item from a pasted draft.** A task written elsewhere has to be copied
  in field by field.
  *Recommended:* after the one editor, a Paste draft box that fills it from
  labeled text (`Title:`, `Schedule:`, `Consumables:`, `Procedure:`) for
  review before saving. The same parser could take a list, which would cover
  the deferred bulk entry of defects.

Suggested order: the one editor, then procedure blocks (which add to it),
then these two.

## Defects: decisions (2026-12-12)

- IDs `D001`, ...; `severity` hazard, major or minor (required); `source`
  free text (optional).
- Never on the biweekly packet.
- Closed simply (optional note) or reopened; not deferred, delayed or
  cancelled. No tie to the R or Q item that fixes it.
- A change of severity or source is an `updated` event.

## Deferred

- Print the report directly from the web page.
- Counts to Home Assistant: due, overdue and open-defect counts and the
  `check` result over MQTT (2026-12-12: not needed now).
- Bulk entry of defects from a list (an inspection report's findings). Add
  when a long list actually arrives.

## Decided against

- Issuing the report automatically and sending it as a notification
  (2026-12-13): producing the report is a manual step, so a notification
  adds nothing.
- Schedules driven by usage (e.g. furnace run-hours); data only flows out
  to Home Assistant.
- Backups beyond Home Assistant's own and the Copy on GitHub.
- Converting existing R or Q items to defects (2026-12-12).
- Tying a defect's closing to the R or Q item that fixes it (2026-12-12).
- Tags (other systems' IDs on items, 2026-12-12): a reader that keeps its
  own references to items (`related` lists in a home wiki) already links
  them to devices and entities; storing the link twice adds code and a
  data-format change for no new capability.
