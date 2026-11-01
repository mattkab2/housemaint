# House Maintenance

Tracks the house's corrective (R), proactive (Q) and ongoing (P) maintenance
and prints the biweekly report: a summary page plus one tracking sheet per
item. Open it from **Maintenance** in the sidebar.

## Where the data is

Everything lives in the add-on's config folder: `/addon_configs/local_housemaint`
over Samba. It is included in Home Assistant's backups. The command line
(`maint --data <that folder>`) works on it from another computer too.

The folder is versioned with git: every change is committed, including files
copied in or edited by hand while the add-on was stopped (they're committed at
the next start).

## Item IDs

Repairs and improvements are R001, Q001, ... Ongoing tasks carry their type:
P-HVAC01, P-PLMB01, ... (APPL appliances, ELEC electrical, EXTR exterior, HVAC
heating and cooling, INTR interior, PLMB plumbing, SAFE safety, YARD yard).
Change a task's type in its Schedules editor; it gets a new ID, and the old one
(including on printed QR codes) still finds it.

## Related items

**More → Link to another item** in an item's panel links two related items,
for example a repair and the recurring check it calls for. Each lists the
other under **Related** (a tap opens it) and on its printed sheet. The New
item dialog can link a new item to the one that's open. Links don't change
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
(Schedules page, **Edit**, "Consumables": one per line, `Name: part`, e.g.
`Furnace filter: 16x25x1 MERV 8`). The list prints on the task's sheet, and the
task is reported to Home Assistant over MQTT.

**Setup, once:** install the **Mosquitto broker** app from the app store,
start it, and accept the MQTT integration Home Assistant then offers. Within a
minute this add-on's log shows "MQTT: connected". Until there's a broker, the
add-on works as before, checks for one every minute, and says in the log why
it has none. The `mqtt` option turns it off.

**Entities**, one device per task (named after it), for example for P-HVAC02:

| Entity | State |
|---|---|
| `sensor.housemaint_p_hvac02_remaining` | percent of the interval left: 100 just after a change, 0 on the due date, and 0 while overdue |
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
  prints none. Other files are only listed on the sheet. The Reports page
  starts at this choice and can change it for one report.
- **git_history**: keep the git history of the data folder (on by default).
- **mqtt**: report consumables to Home Assistant when the Mosquitto broker app is
  installed (on by default).

## Updating

Keep **Back up before updating** ticked in Home Assistant's update dialog. If
an update changes how data is stored, the add-on upgrades the folder on its
first start, after copying it to `.snapshots/`. The log shows what it did. An
older version refuses to start on upgraded data; restore the backup instead.

## Log

The log shows the time zone in use, the data folder, and what `maint check`
finds at each start, including whether the next report compiles.
