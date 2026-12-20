# Roadmap

Done through 1.6.0: the core (data format, rules, LaTeX packet, CLI,
checks, versioning), the web page, the Home Assistant add-on (installed
from this repository), seasonal checklists, backdated reports, consumables
over MQTT with per-part seasons and life, links between items, the phone
layout, Markdown enclosures, the Copy on GitHub with `export/status.json`,
defects (D items) with the Defects report, and made-up test data so the
repository can be shared. Details are in
[addon/CHANGELOG.md](../addon/CHANGELOG.md).

## Next

Proposed 2026-12-20, not yet ordered. A maintainability pass (less code,
comments current) follows each release.

- **One Save for the whole item.** The Notes tab has a form and a Save
  button per field (Comments, Next Steps, Procedure, Reference), so
  editing two fields and saving one loses the other edit. One form, one
  Save; only the fields that changed are written, each with its own
  `updated` event as now. Warn before leaving the panel with unsaved
  changes.
- **Check a PDF when it's attached.** `enclose()` takes any file; an
  encrypted or invalid PDF is found only by `maint check` or when the
  packet is built, and then the packet drops every enclosure, not just
  that one. Run the same test as `check.py` at attach time, in the CLI and
  the web page, and refuse the file with the reason. Vendor manuals are
  often encrypted against editing (print allowed); the message should say
  to re-save the file without encryption first.
- **Pages to print, per enclosure.** Every enclosure prints in full, and
  new ones print in the next packet by default, so a long manual attached
  for reference adds dozens of pages (or a multilingual one prints every
  language). An optional `pages` on each enclosure: all (default), a range
  such as `1-24`, or none (kept on file, never printed). Set when
  attaching and changed with `maint correct ... enclosure N --pages`. A
  data-format change (Enclosure gains a field); pdfpages takes the range
  as is. Markdown enclosures and images: all or none only.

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
