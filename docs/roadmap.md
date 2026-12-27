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
