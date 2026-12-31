# Changelog

## 0.4.0-beta20

- Fix: the camera picture of "Print finished" is also in time with an own end code that turns the bed heating off late
- Files tab: download print files and timelapse videos from the SD card of the printer and from Home Assistant
- New API: `GET /api/printers/{serial}/files/download`

## 0.4.0-beta19

- Notification "Print finished": the camera picture is taken before the bed goes down, so that the print is visible
- Printer card: during a print the fans are below the picture, without a gap

## 0.4.0-beta18

- Printer card: lights that are on are yellow

## 0.4.0-beta17

- Printer card: the buttons for power and for switching off after the print are red

## 0.4.0-beta16

- Bed leveling and timelapse are directly above the print buttons, no longer hidden in "More settings"

## 0.4.0-beta15

- Printer card: button to switch the printer off after the print, as soon as the nozzle is below 100 °C (needs a power plug)
- Fix: the camera picture on the printer card is shown completely, it was cut at the sides

## 0.4.0-beta14

- 3D previews show the whole print bed of the printer with its size, and the model where it is placed on it
- G-code preview: shows the prime line of the start code

## 0.4.0-beta13

- MakerWorld search: `#tag` finds models by tag, `@name` finds users with all their models
- MakerWorld search: an opened model shows its tags and a button for all models of its author; sorting by downloads, likes or date
- MakerWorld search: "Back" returns to the earlier results

## 0.4.0-beta12

- Limits: files over 512 MB, 3MF files with too large content and files that would fill the storage are refused with a clear message
- Several plates in the pipeline no longer need several copies of the file; large files no longer block the page
- Several open pages share their requests to Home Assistant
- Fix: with different versions of app and slicer service, a beta counted as newer than its release
- Removed: unused `/api/health`

## 0.4.0-beta11

- Theme, language, dashboard card, slicer service and storage are on the configuration page in Home Assistant again
- Tab "Settings": plug, lights and phones are text fields with completion, for names and entities
- Fix: the list of entities failed in installations where an integration has an invalid state (HTTP 500)

## 0.4.0-beta10

- All settings are now in one place, the tab "Settings" (before: "Account"), and count without a restart. The configuration page in
  Home Assistant is no longer used: its values are taken over at the first start, then it is emptied
- Power plug and additional lights: chosen with a search by name, instead of the options of 0.4.0-beta9
- Notifications: choose the phones from a list, send a test message
- Slicer service: the connection is checked when it is saved

## 0.4.0-beta9

- Printer card: on/off button for the power plug of the printer (option `power_switch`), asks before switching off and warns
  during a print or with a hot nozzle
- Printer card: shows clearly that the printer is off or not reachable, without the old values
- Printer card: buttons for additional lights (option `extra_lights`)

## 0.4.0-beta8

- Fix: an error of one printer no longer stops the monitoring of the others
- Fix: "Add to pipeline" of an earlier slice job uses the printer of that job, not the selected one
- Fix: a damaged cloud.json no longer prevents the start; settings and login are written safely

## 0.4.0-beta7

- Fix: while Home Assistant restarts the printers no longer disappear, and the page and the entities recover by themselves
- Fix: device lists of large Home Assistant installations (over 4 MB) are read
- The page opens immediately, also while Home Assistant is still starting

## 0.4.0-beta6

- Presets tab: set the default printer, machine, process and filament preset without a model; own presets can be saved without changes

## 0.4.0-beta5

- Presets tab: own process presets from a base preset and changed settings, to choose for every model
- New API: `GET`, `POST` and `DELETE /api/own-presets`

## 0.4.0-beta4

- Fix: a failed print start no longer blocks the pipeline; it can be repeated or removed, with the same checks as every start

## 0.4.0-beta3

- Files tab: G-code that the printer unpacked from a listed 3MF is hidden

## 0.4.0-beta2

- Files tab: files on the SD card of the printer and in the media cache of Home Assistant, in sections that can be folded
- Print stored files again, or slice them again with other settings if they still have their model
- Set filament of a tray with manufacturer (Bambu Lab, SUNLU, eSUN, Polymaker, Overture, generic)
- Printer card: filaments drawn as spools, target temperature always shown
- Fix: FTPS accepts the self-signed certificate of the printer (trusted on first use, stored per printer)
- New API: `GET /api/printers/{serial}/files`, `POST /api/printers/{serial}/files/open`, `POST /api/files/{id}/print`,
  `GET /api/filament-types`

## 0.4.0-beta1

- Printer card: live camera or cover image, print progress, AMS with humidity, printer details; controls for
  pause/resume/stop, chamber light, camera, print speed, target temperatures and fans, axes and extruder, loading,
  unloading and setting filament, RFID, skipping objects
- New API: `GET /api/printers/{serial}/image`, `POST /api/printers/{serial}/control`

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
