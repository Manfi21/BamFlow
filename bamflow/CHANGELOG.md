# Changelog

## 0.4.0

### Printer card

- Live camera or cover image, progress, temperatures, fans, AMS with humidity and filaments as spools, printer details
- Controls: pause, resume, stop, chamber light, camera, speed, target temperatures, fans, axes and extruder, loading, unloading and
  setting filament (with manufacturer), RFID, skipping objects
- Power plug of the printer (optional): on and off with a question first, and switching off after the print as soon as the nozzle is
  below 100 °C
- Buttons for additional lights (optional); shows clearly that the printer is off or not reachable

### Files, models and presets

- Files tab: print files on the SD card of the printer and in Home Assistant can be printed again, sliced again and downloaded,
  timelapse videos downloaded
- MakerWorld search: `#tag` finds models by tag, `@name` finds users; tags and all models of the author of a model, sorting, and "Back" to
  the earlier results
- Presets tab: default printer and presets, own process presets from a base preset and changed settings
- 3D previews show the print bed with its size and the place of the model, the G-code preview also the prime line
- Bed leveling and timelapse are directly above the print buttons

### Settings and notifications

- Tab "Settings" (before: "Account"): power plug, lights, notifications and Bambu login, with completion of names and without a restart.
  Notification settings of the configuration page are taken over once
- Notifications: test message; the camera picture of a finished print is taken before the bed goes down

### Reliability

- While Home Assistant restarts, the printers no longer disappear, and page, entities and notifications recover by themselves
- A failed print start no longer blocks the pipeline; it can be repeated or removed
- "Add to pipeline" of an earlier slice job uses the printer of that job
- An error of one printer no longer stops the monitoring of the others; damaged settings files no longer prevent the start
- Large Home Assistant installations: device lists over 4 MB are read
- Limits: files over 512 MB, 3MF files with too large content and files that would fill the storage are refused with a clear message
- Several plates in the pipeline need no copies of the file; open pages share their requests to Home Assistant
- FTPS accepts the self-signed certificate of the printer (trusted on first use, stored per printer)

### API

- New: `/api/own-presets`, `/api/printers/{serial}/image`, `/control`, `/files`, `/files/open` and `/files/download`,
  `POST /api/files/{id}/print`, `GET /api/filament-types`; removed: `/api/health`

## 0.3.21

- Fix: HA config entries read from .storage, device and entity registries via WebSocket API

- Stability: handle corrupt pipeline.json, options.json, settings.json gracefully at startup
- Security: FTPS upload now uses TOFU (Trust on First Use) for TLS certificate verification
- Pipeline: retry print start without re-upload when upload succeeded but start_print failed
- Limits: MAX_COPIES reduced from 500 to 50 to prevent OOM
- Cleanup: remove cache file on upload failure; clear rejected token set on new login
- Logging: unparseable slicer progress lines logged at debug level
- Error messages sanitized (file paths hidden)
- Backup config: clarified pipeline queue is ephemeral/not backed up
- Health endpoint: GET /api/health returns slicer, cloud, printer, mqtt status
- Config: SLICER_VERSION configurable via BAMBU_SLICER_VERSION env var
- API: /api/meta no longer exposes email
- Architecture: ha-bambulab storage coupling removed — printers, cloud account, trays, sensors now use HA Supervisor API

## 0.3.19

- Ready-made images for amd64 and arm64 from GitHub: Home Assistant downloads BamFlow instead of building it
- Backups contain only the settings and the Bambu login of BamFlow, no longer the Docker image
- The slicer service also uses the ready-made image

## 0.3.18

- Home Assistant backups no longer contain models, slice jobs, pipeline and log of BamFlow

## 0.3.17

- Home Assistant on ARM (64 bit): BamFlow runs in Home Assistant, slicing runs in the slicer service on an x86-64 computer in the network
- Options **Slicer address** and **Slicer key**; also usable on x86-64 to slice on a faster computer

## 0.3.16

- Fixed: camera snapshot in notifications, the camera switch was read instead of the camera

## 0.3.15

- Notifications: camera snapshot taken when the print finishes, cover image if the camera delivers no picture

## 0.3.14

- Notifications: tapping opens BamFlow, camera picture when a print has finished, cover image when it failed, was canceled or paused
- Notifications: reasons of errors in German
- The dashboard card finds the app again after a change between the local and the GitHub version

## 0.3.13

- Phone notifications as options: print finished, errors, pause, print started and slicing
- Button in the notification starts the next print when the plate is empty
- Pipeline sensor: print time and weight of the next print, material warning, last finished print

## 0.3.12

- Options for theme (system, light, dark) and language (system, English, German)
- Neutral grey and white backgrounds, text in the green theme color

## 0.3.11

- Option **Install BamFlow card**: the app installs the dashboard card and keeps it up to date
- The app has write access to the Home Assistant configuration folder, used only for `www/bamflow-card.js` with this option
- Dark green theme, icon and logo

## 0.3.9

- STL prints have the color of the chosen spool in picture and G-code
- Question before the start when the spool holds another material than sliced
- App log shows the spool of every started print

## 0.3.8

- Dashboard card with the complete BamFlow page (`bamflow-card.js`)

## 0.3.7

- App starts again on machines with a basic CPU type (KVM/Proxmox default)

## 0.3.6

- Every sliced plate has a picture, also of STL files

## 0.3.5

- Picture, weight and filament use of prints appear in ha-bambulab

## 0.3.4

- Print start is refused with a message when the printer blocks control (LAN-only and developer mode off)
- Slice jobs stay in the list after a restart
- Delete slice jobs, clear the pipeline, remove a print that is shown as printing but did not start

## 0.3.3

- Configuration page: number of kept slice jobs and models
- Progress for slicing (with current step), model upload, MakerWorld download and transfer to the printer
- MakerWorld print profiles: author, number of prints and rating, most printed first

## 0.3.2

- Adjustments per print: supports, walls, infill, layer height, top and bottom layers, brim, raft, seam, ironing, vase mode,
  fuzzy skin, print sequence
- Slicing errors with the reason from the slicer log and slicer warnings (e.g. missing supports), shown on every tab

## 0.3.1

- Account tab reports an expired Bambu login and offers a new login

## 0.3.0

- Bambu login of the ha-bambulab integration is used automatically, own login optional
- Login by e-mail code without password (accounts made with Google, Apple or Facebook)
- Printer status and AMS trays on the Print tab, also without a model
- G-code preview in 3D with layer slider, colored by filament or line type

## 0.2.0

- Log tab: app log (kept across restarts, 2 MB) and BambuStudio log per job, filter and download
- App version from `config.yaml`, changelog shown by Home Assistant on updates
- Updates reuse the BambuStudio image layer
- Upload result of ha-bambulab is evaluated by its status field
- Leftover job files of earlier runs are removed at startup

## 0.1.0

- First version
