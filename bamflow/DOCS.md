# BamFlow

Headless BambuStudio slicing inside Home Assistant. Prints are sent through the Bambu Lab integration
([ha-bambulab](https://github.com/greghesp/ha-bambulab)).

## Contents

- [Requirements](#requirements)
- [Usage](#usage)
- [Configuration](#configuration)
- [Copies](#copies)
- [Print pipeline](#print-pipeline)
- [Notifications](#notifications)
- [Presets](#presets)
- [Account data](#account-data)
- [Slicer service](#slicer-service)
- [Transfer and print start](#transfer-and-print-start)
- [Dashboard card](#dashboard-card)
- [Entities](#entities)
- [Limitations](#limitations)

## Requirements

| Item | Requirement |
|---|---|
| Home Assistant host | amd64, or arm64 together with a [slicer service](#slicer-service): BambuStudio has no Linux build for arm64 |
| ha-bambulab | v3.x, printer configured with IP address and access code |
| Printer | LAN-only mode with Developer Mode (current firmware blocks unsigned commands otherwise) |
| MQTT | Mosquitto broker app and the MQTT integration (for the entities) |

## Usage

The page follows the browser language (German or English) and its light or dark mode, unless set in the
[configuration](#configuration).

| Tab | Content |
|---|---|
| Print | printer card with camera, controls and AMS; model with 3D preview or from MakerWorld, plate and printer, filament (AMS trays), adjustments, print options |
| Pipeline | live printer status, waiting prints, slice jobs, G-code in 3D (layer slider, color by filament or line type) |
| Filament | spools of the filament library |
| Presets | default printer and presets, own process presets |
| Files | print files on the SD card of the printer and in Home Assistant: print or slice again, download; timelapse videos: download |
| Settings | power plug, additional lights, notifications, Bambu login |
| Log | app log and BambuStudio log per job; check it for personal data before sharing |

1. Bambu account: the login of ha-bambulab is used if it has one. Otherwise, or for another account, log in in the tab
   **Settings** (password, then e-mail or authenticator code). Accounts made with Google, Apple or Facebook: leave the password
   empty, Bambu sends a code by e-mail.
   Only the token is stored (`/data/cloud.json`); it expires after about 90 days.
2. Tab **Print**: drop an STL/3MF, choose a model with **Search MakerWorld**, or paste a model URL
   (`https://makerworld.com/.../models/<id>#profileId-<id>`). Searching works without login, downloading needs it.
   The search finds models by text, one tag with `#benchy` and users with `@name`. A model shows its tags and all models of its author.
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
| `slicer_url`, `slicer_key` | empty | slice on another computer, see [Slicer service](#slicer-service) |
| `keep_jobs` | 10 | finished slice jobs kept with sliced file and slicer log |
| `keep_models` | 20 | uploaded and downloaded models kept |

Restart the app after a change. Power plug, additional lights, notifications and the Bambu login are in the tab **Settings** of
BamFlow and count at once; entities and phones are completed while typing.

With a power plug the printer card also has a button **Switch off after the print**. It counts once: when the print is over (finished,
failed or canceled) and the nozzle is below 100 °C, the plug is switched off, also if other prints wait in the pipeline. A print started
before that is finished first.

Home Assistant backups contain the configuration and settings, the chosen presets and the Bambu login. Models, slice jobs, the pipeline and the
log are left out; after a restore they are empty.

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

## Notifications

BamFlow sends notifications to phones with the Home Assistant companion app. No automation is needed.

Settings tab → **Notifications**: type the phones and choose when to send. Changes count at once; **Send a test message** checks them.

| Notification | Default | Sent when |
|---|---|---|
| Print finished | on | a print has finished; if another one is waiting: its name, print time and weight, and the button **Plate is empty, print next** |
| Error or canceled print | on | a print failed or was canceled, printer error (print error, HMS) with code and text, pipeline stopped with the reason |
| Print paused | on | the printer pauses |
| Print started, slicing finished | off | a print has started, slicing has finished or failed |

- Applies to all printers of ha-bambulab, also to prints that were not started by BamFlow.
- The button only starts the print named in the notification. If the start is refused (e.g. other material in the tray),
  the reason comes as a notification.
- Tapping the notification opens BamFlow.
- Picture: camera snapshot taken after the last layer, as soon as the nozzle or the bed cools down and before the bed goes down, or when the
  print finishes if the printer does not report that in time (cover image if the camera delivers none), cover image when it
  failed, was canceled or paused. The last snapshot of each printer is kept in `/media/bamflow`.
- Language: option `language`, with `system` the language of Home Assistant. Unknown reasons of errors are in English.
- Own automations: use the [entities](#entities) of BamFlow and the device triggers of ha-bambulab.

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

## Slicer service

Slices on an x86-64 computer in the network. Required if Home Assistant runs on ARM (64 bit), optional on amd64.

```
Home Assistant (ARM) + BamFlow  --model, presets-->  x86-64 computer: slicer service
                                <--sliced file-----
```

Requirements for the computer: x86-64, Docker, a fixed IP address, about 2 GB of free disk space.

### Install

On the x86-64 computer. `V` is the version shown on the app page of BamFlow in Home Assistant.

```bash
# once: create the key and show it
echo "SLICER_KEY=$(openssl rand -hex 16)" > ~/bamflow-slicer.env && chmod 600 ~/bamflow-slicer.env
cat ~/bamflow-slicer.env

V=0.4.0-beta20
docker run -d --name bamflow-slicer --restart unless-stopped -p 8098:8098 --env-file ~/bamflow-slicer.env \
  ghcr.io/manfi21/bamflow:$V /venv/bin/python -m app.remote
docker logs bamflow-slicer  # "BamFlow slicer service 0.4.0-beta20 started"
```

In Home Assistant: BamFlow → Configuration, then restart the app:

| Option | Value |
|---|---|
| Slicer address | `http://<IP address of the computer>:8098` |
| Slicer key | the value behind `SLICER_KEY=` |

The app log shows `slicer service ... connected`, or the reason why not.

### Update

App and service must have the same version, otherwise BamFlow refuses to slice and names the side to update. After an update of
the app, on the x86-64 computer:

```bash
V=0.4.0-beta20  # new version of the app
docker pull ghcr.io/manfi21/bamflow:$V && docker rm -f bamflow-slicer
docker run -d --name bamflow-slicer --restart unless-stopped -p 8098:8098 --env-file ~/bamflow-slicer.env \
  ghcr.io/manfi21/bamflow:$V /venv/bin/python -m app.remote
```

### Behavior

- Computer off or not reachable: the slice job fails with a message. Pipeline, notifications and the start of sliced prints go on.
- One job at a time; models are deleted from the service after the job.
- The connection is not encrypted: use it only in the home network, do not forward the port to the internet.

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
3. Dashboard → Edit → Add card → **BamFlow**, or add it as YAML (**Manual** card):

```yaml
type: custom:bamflow-card
height: 85vh  # optional, any CSS length
```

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
| `app` | found automatically | app slug, from the address of the app page |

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
| `sensor.bamflow_<printer>_pipeline` | pipeline state; attributes: waiting, current, next, next_print_time_s, next_weight_g, material_warning, last_finished, error |
| `button.bamflow_<printer>_plate_empty_print_next` | release the next print |

## Limitations

- MakerWorld and Bambu cloud APIs are unofficial; they may change or be blocked by Cloudflare.
- H2D/H2D Pro dual nozzle: no nozzle assignment per filament; only the main external spool is offered.
- The printer signs its TLS certificate itself: the FTPS connection trusts the first certificate and refuses another one later.
- Model files up to 512 MB, 3MF content up to 2 GB unpacked; at least 300 MB of storage stay free.
- The 3D preview shows the base color of each part, not painted colors; models with more than 300 MB geometry have none.
- Pictures drawn by the app (STL, 3MF without picture) show the base color of each part.
