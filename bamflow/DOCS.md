# BamFlow

Headless BambuStudio slicing inside Home Assistant. Prints are sent through the Bambu Lab integration
([ha-bambulab](https://github.com/greghesp/ha-bambulab)).

## Contents

- [Requirements](#requirements)
- [Usage](#usage)
- [Configuration](#configuration)
- [Copies](#copies)
- [Print pipeline](#print-pipeline)
- [Presets](#presets)
- [Account data](#account-data)
- [Transfer and print start](#transfer-and-print-start)
- [Dashboard card](#dashboard-card)
- [Entities](#entities)
- [Limitations](#limitations)

## Requirements

| Item | Requirement |
|---|---|
| Home Assistant host | amd64 (BambuStudio has no Linux build for arm64) |
| ha-bambulab | v3.x, printer configured with IP address and access code |
| Printer | LAN-only mode with Developer Mode (current firmware blocks unsigned commands otherwise) |
| MQTT | Mosquitto broker app and the MQTT integration (for the entities) |

## Usage

The page follows the browser language (German or English) and its light or dark mode, unless set in the
[configuration](#configuration).

| Tab | Content |
|---|---|
| Print | printer status and AMS trays, model with 3D preview, plate and printer, filament (AMS trays), more settings |
| Pipeline | live printer status, waiting prints, slice jobs, G-code in 3D (layer slider, color by filament or line type) |
| Filament | spools of the filament library |
| Account | Bambu login |
| Log | app log and BambuStudio log per job; check it for personal data before sharing |

1. Bambu account: the login of ha-bambulab is used if it has one. Otherwise, or for another account, log in in the tab
   **Account** (password, then e-mail or authenticator code). Accounts made with Google, Apple or Facebook: leave the password
   empty, Bambu sends a code by e-mail.
   Only the token is stored (`/data/cloud.json`); it expires after about 90 days.
2. Tab **Print**: drop an STL/3MF, choose a model with **Search MakerWorld**, or paste a model URL
   (`https://makerworld.com/.../models/<id>#profileId-<id>`). Searching works without login, downloading needs it.
3. Select plate, printer and number of copies. The machine preset follows the printer (0.4 mm nozzle).
4. Check the AMS trays (suggested: same type, closest color). A warning is shown when filaments of different colors
   use the same tray.
5. **Adjustments** (only for this print): supports, walls, infill; collapsed: layer height, top and bottom layers, brim, raft, seam,
   ironing, fuzzy skin, vase mode, print sequence. Changed values also replace the values of single parts of a 3MF.
6. **More settings**: machine, process and filament presets, bed type, print options.
7. **Add to pipeline**, **Print now** (plate is empty) or **Slice only**.

## Configuration

| Option | Default | Meaning |
|---|---|---|
| `theme` | system | `system`, `light` or `dark` |
| `language` | system | `system`, `en` or `de` |
| `install_card` | off | install the [dashboard card](#dashboard-card) at the start and keep it up to date |
| `keep_jobs` | 10 | finished slice jobs kept with sliced file and slicer log |
| `keep_models` | 20 | uploaded and downloaded models kept |

Everything else is read from Home Assistant or set in the app. Restart the app after a change.

## Copies

- Copies are arranged automatically; what does not fit goes to further plates, each a separate print.
- If the slicer cannot arrange the copies (e.g. a model as large as the plate), the plate is sliced once in its
  original position and added to the pipeline once per copy.
- 3MF: the objects of the selected plate are copied with their settings and colors, and rearranged.

## Print pipeline

One queue per printer, kept across restarts.

| State | Meaning |
|---|---|
| `waiting` | prints are waiting; starts after **Plate is empty** (web UI or HA button) |
| `uploading`, `printing` | current print |
| `halted` | failed, stopped or not started; the print is first in the queue again: remove it, or resume to repeat it |
| `empty` | nothing to do |

- The printer must be idle for a release. Nothing starts without a release.
- **Remove** and **Clear pipeline** only change the queue, they do not stop the printer. Not possible during the transfer.
- Slice jobs are deleted one by one or with **Delete all finished**; prints in the pipeline keep their own copy.
- If a spool holds another material than sliced, the start must be confirmed on the page. The Home Assistant button and
  **Print now** do not start such a print; the reason is in the log or at the job.
- The AMS mapping is fixed when a print is added; check the trays if filaments were changed since.

Phone notification with release (replace the printer name in the entity ids and the notify service):

```yaml
triggers:
  - trigger: state
    entity_id: sensor.bamflow_PRINTER_pipeline
    from: printing
    to: [waiting, halted]
actions:
  - action: notify.mobile_app_PHONE
    data:
      message: "Print finished. Is the plate empty?"
      data:
        actions:
          - action: PIPELINE_RELEASE
            title: Plate is empty, print next
  - wait_for_trigger:
      - trigger: event
        event_type: mobile_app_notification_action
        event_data:
          action: PIPELINE_RELEASE
  - action: button.press
    target:
      entity_id: button.bamflow_PRINTER_plate_empty_print_next
```

## Presets

| Source | Reference | Notes |
|---|---|---|
| BambuStudio system presets | preset name | from the bundled BambuStudio version |
| Synced user presets | `cloud:<name>` | needs login; resolved against their system parent |

| Input | Machine | Process / filament |
|---|---|---|
| STL | selected preset | selected presets (required); bed type default from the printer model; auto-arrange |
| 3MF | selected preset (target printer) | from the 3MF unless overridden; presets made for another printer are replaced by the same preset for the target printer (e.g. `@BBL X1C` → `@BBL P1S 0.4 nozzle`) |

## Account data

| Data | Use |
|---|---|
| Synced machine, process and filament presets | selectable as `cloud:<name>` |
| Filament library (spools, remaining weight) | listed; warning when a print needs more than the fullest matching spool (same filament and color) holds |
| MakerWorld favorites | **Search MakerWorld** → **My favorites** |

The app only reads this data; the remaining weight is not reduced by prints of this app.

## Transfer and print start

1. The sliced file is copied to `/media/ha-bambulab/<serial>/prints/` and ha-bambulab uploads it to the printer
   (`/api/bambu_lab/ensure_cache_file`).
2. If that fails, the app uploads it itself over FTPS (port 990, user `bblp`, access code from ha-bambulab).
3. The print starts through the service `bambu_lab.print_project_file`.

| AMS mapping | Result |
|---|---|
| all used filaments on AMS trays | `use_ams: true`, `ams_mapping` per filament (`-1` = unused) |
| all used filaments on the external spool | `use_ams: false` |
| mixed AMS and external spool | refused |

## Dashboard card

The card shows the complete page on a dashboard.

1. App page → Configuration → switch on **Install BamFlow card**, save and restart the app.
2. Reload the dashboard in the browser. If the log says that the folder `www` is new, restart Home Assistant first.
3. Dashboard → Edit → Add card → **BamFlow**.

| Item | Detail |
|---|---|
| Written | `/homeassistant/www/bamflow-card.js` and one entry in Settings → Dashboards → ⋮ → Resources |
| Rights | Home Assistant grants write access only for the whole configuration folder; the app writes no other file there |
| Resources managed in YAML | not possible, add `/local/bamflow-card.js` as JavaScript module there; the file is copied |
| Without the option | copy [bamflow-card.js](https://github.com/Manfi21/BamFlow/blob/main/bamflow/bamflow-card.js) to `www` and add the resource by hand |
| Removal | delete the resource entry and the file; uninstalling the app does not remove them |

Card options:

| Option | Default | Meaning |
|---|---|---|
| `height` | `85vh` | height of the card, any CSS length |
| `app` | set by the installation, else found through the sidebar entry | app slug, from the address of the app page |

## Entities

Device **BamFlow** (MQTT Discovery):

| Entity | Content |
|---|---|
| `sensor.bamflow_job_state` | queued, slicing, sliced, done, error; attributes: message, file |
| `sensor.bamflow_job_progress` | % |
| `sensor.bamflow_last_print_time` | estimated print time of the last slice (s) |
| `sensor.bamflow_last_filament` | filament weight of the last slice (g) |
| `sensor.bamflow_last_file` | file of the last slice |
| `select.bamflow_printer/machine/process/filament` | defaults for the web UI |
| `button.bamflow_print_last_job` | add the last sliced job to the pipeline and start it if the printer is free |
| `sensor.bamflow_<printer>_pipeline` | pipeline state; attributes: waiting, current, next, error |
| `button.bamflow_<printer>_plate_empty_print_next` | release the next print |

## Limitations

- MakerWorld and Bambu cloud APIs are unofficial; they may change or be blocked by Cloudflare.
- H2D/H2D Pro dual nozzle: no nozzle assignment per filament; only the main external spool is offered.
- Printer TLS certificate is not verified for the FTPS fallback (LAN only).
- The 3D preview shows the base color of each part, not painted colors; models with more than 300 MB geometry have none.
- Pictures drawn by the app (STL, 3MF without picture) show the base color of each part.
