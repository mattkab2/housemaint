# Roadmap

Done through 1.8.0: the core (data format, rules, LaTeX packet, CLI,
checks, versioning), the web page, the Home Assistant add-on (installed
from this repository), seasonal checklists, backdated reports, consumables
over MQTT with per-part seasons and life, links between items, the phone
layout, Markdown enclosures, the Copy on GitHub with `export/status.json`,
defects (D items) with the Defects report, one Save for an item's notes,
PDFs checked when attached, pages to print per enclosure, one item editor, procedures in blocks
with a Procedure tab, and made-up test data so the
repository can be shared. Details are in
[addon/CHANGELOG.md](../addon/CHANGELOG.md).

## Next

A maintainability pass (less code, comments current) follows each release;
1.8.0's is due.

- **Consumables replaced only if needed** (agreed 2026-12-30). Every consumable on an interval,
  yearly or as-needed task counts as replaced each time the task is done, so
  a spare bulb is reported to Home Assistant as new after every cleaning.
  Record a replacement doesn't correct that: only the parts of seasonal tasks
  are tracked one by one.
  *Recommended:* extend the `@` form: `Bulb: G9 40 W @ if needed`. Complete
  lists the task's consumables on every kind of schedule, with these set to
  "Not replaced". Home Assistant gets their real last-replaced date and no
  due date or life. Changes the data format, so it needs a migration check.
  Goes well with optional blocks.

## Proposed

Suggested 2026-12-30, not yet agreed.

- **New item from a pasted draft.** A task written elsewhere has to be copied
  in field by field.
  *Recommended:* a Paste draft box in the item editor that fills it from
  labeled text (`Title:`, `Schedule:`, `Consumables:`, `Procedure:`) for
  review before saving. The same parser could take a list, which would cover
  the deferred bulk entry of defects.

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
