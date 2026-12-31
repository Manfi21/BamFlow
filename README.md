# BamFlow for Home Assistant

![BamFlow](bamflow/logo.png)

Slice and print on a Bambu Lab printer from the browser or phone, without a PC. BamFlow runs BambuStudio inside
Home Assistant, queues the prints and starts them through the Bambu Lab integration
([ha-bambulab](https://github.com/greghesp/ha-bambulab)).

## Contents

- [Benefits](#benefits)
- [Screenshots](#screenshots)
- [Features](#features)
- [How a print works](#how-a-print-works)
- [Requirements](#requirements)
- [Restrictions by Bambu Lab](#restrictions-by-bambu-lab)
- [Installation](#installation)
- [Dashboard card](#dashboard-card)
- [Documentation](#documentation)
- [Disclaimer](#disclaimer)
- [License](#license)

## Benefits

| Situation | With BamFlow |
|---|---|
| Model found on the phone | search MakerWorld, slice and print from the same page |
| Several prints in a row | queue per printer; the next print starts after you confirm the empty plate |
| No PC with BambuStudio at hand | slicing runs on the Home Assistant host |
| Printer in LAN-only mode | prints are sent over the local network |
| Controls and slicing in different apps | status, camera, controls and slicing on one page, also as a dashboard card |
| Printer stays on after a print | one button: the power plug goes off once the print is over and the nozzle is below 100 °C |

## Screenshots

**Printer card: status, controls and AMS**

| Light | Dark |
|---|---|
| <img src="docs/images/printer-light.png" alt="Printer card in the light theme with progress, temperatures, fans, speed and AMS spools"> | <img src="docs/images/printer.png" alt="Printer card in the dark theme with progress, temperatures, fans, speed and AMS spools"> |

| Model, filament and AMS tray | Print queue |
|---|---|
| <picture><source media="(prefers-color-scheme: light)" srcset="docs/images/print-light.png"><img src="docs/images/print.png" alt="Print tab with 3D preview on the print bed and AMS trays"></picture> | <picture><source media="(prefers-color-scheme: light)" srcset="docs/images/pipeline-light.png"><img src="docs/images/pipeline.png" alt="Pipeline tab with running and waiting prints"></picture> |

| MakerWorld search by text, #tag or @user | Print profiles of a model |
|---|---|
| <picture><source media="(prefers-color-scheme: light)" srcset="docs/images/search-light.png"><img src="docs/images/search.png" alt="MakerWorld search results for a tag"></picture> | <picture><source media="(prefers-color-scheme: light)" srcset="docs/images/makerworld-light.png"><img src="docs/images/makerworld.png" alt="MakerWorld model with tags and print profiles"></picture> |

| G-code in 3D | Adjustments for one print |
|---|---|
| <picture><source media="(prefers-color-scheme: light)" srcset="docs/images/gcode-light.png"><img src="docs/images/gcode.png" alt="G-code preview by line type and layer on the print bed"></picture> | <picture><source media="(prefers-color-scheme: light)" srcset="docs/images/adjustments-light.png"><img src="docs/images/adjustments.png" alt="Adjustments with supports, walls and infill"></picture> |

| Files on the printer and in Home Assistant | Power plug, lights and notifications |
|---|---|
| <picture><source media="(prefers-color-scheme: light)" srcset="docs/images/files-light.png"><img src="docs/images/files.png" alt="Files tab with stored prints"></picture> | <picture><source media="(prefers-color-scheme: light)" srcset="docs/images/settings-light.png"><img src="docs/images/settings.png" alt="Settings tab with power plug, lights and notifications"></picture> |

## Features

| Area | Functions |
|---|---|
| Printer card | camera or cover image, progress, temperatures, fans, AMS with humidity, printer errors |
| Printer controls | pause, resume, stop, speed, target temperatures, fans, axes, extruder, chamber light, skipping objects |
| Power and lights | power plug of the printer, switching off after the print, additional lights (optional) |
| Models | STL and 3MF upload, 3D preview on the print bed of the printer |
| MakerWorld | search by text, `#tag` or `@user`, all models of an author, link, favorites |
| Stored files | print files on the SD card or in Home Assistant again, or slice them again if they contain the model; download files and timelapse videos |
| Presets | BambuStudio system presets, presets synced from the Bambu account, own process presets made in BamFlow, settings of a 3MF |
| Adjustments per print | supports, walls, infill, layer height, brim, raft, seam, ironing, fuzzy skin, vase mode |
| AMS | trays with type and color, suggested mapping, manual change, loading, unloading and setting filament |
| Copies | arranged automatically, further plates when needed |
| Print queue | one per printer, kept across restarts, stops after a failed print |
| Print options | bed leveling, timelapse, flow calibration and more per print |
| Check before printing | G-code in 3D by layer with prime line, print time, filament use, slicer warnings |
| Filament library | spools of the Bambu account, warning when a spool does not hold enough |
| Notifications | print finished with a button for the next print, errors, pause, start; chosen in the settings |
| Home Assistant | sensors and buttons through MQTT for own automations |
| Interface | German and English, light and dark, phone and desktop |

## How a print works

1. Upload a model or choose one from MakerWorld.
2. Check plate, filament and adjustments.
3. **Add to pipeline** or **Print now**.
4. BamFlow slices the model, sends it to the printer and starts it.
5. Clear the plate and confirm it; the next print starts.

## Requirements

- Home Assistant OS or Supervised on amd64, or on ARM (64 bit) with an x86-64 computer in the network that does the slicing
  (BambuStudio has no Linux build for arm64)
- ha-bambulab 3.x with the printer set up locally
- Printer in LAN-only mode with Developer Mode
- Mosquitto broker app and MQTT integration
- Tested printer: P1S with AMS

## Restrictions by Bambu Lab

Printer firmware from X1C 01.08.05.00, P1 01.08.02.00 and A1 01.05.00.00 restricts control by third-party software.

| | Cloud connected | LAN-only with Developer Mode |
|---|---|---|
| Printer status and AMS in BamFlow | yes | yes |
| Slicing, G-code preview, download of the sliced file | yes | yes |
| Print start by BamFlow | no, refused with a message | yes |
| Bambu Handy and cloud monitoring | yes | no |

Details: [ha-bambulab, firmware and authorization](https://github.com/greghesp/ha-bambulab#bambu-lab-firmware-and-authorization).

A Bambu account is optional, also with a printer in LAN-only mode:

| Function | Without account | With account |
|---|---|---|
| STL and 3MF upload, slicing, printing | yes | yes |
| MakerWorld search | yes | yes |
| MakerWorld download and favorites | no | yes |
| Synced presets, filament library | no | yes |

- The login of ha-bambulab is used if it has one. It expires; after that, log in again there or in BamFlow.
- The Bambu cloud and MakerWorld interfaces are unofficial and can change or be blocked at any time.

## Installation

[![Add the repository to Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2FManfi21%2FBamFlow)

1. Use the button, or Settings → Apps → App store → ⋮ → Repositories → add `https://github.com/Manfi21/BamFlow`.
2. Install **BamFlow**. Home Assistant downloads the ready-made image (about 500 MB).
3. Start it and open it from the sidebar.

Home Assistant on ARM: also install the [slicer service](bamflow/DOCS.md#slicer-service) on the x86-64 computer and enter its address and
key in the configuration of the app.

## Dashboard card

The card shows the complete BamFlow page on a dashboard, with the printer card, slicing and pipeline.

1. App page → Configuration → switch on **Install BamFlow card**, save and restart the app.
2. Reload the dashboard in the browser with Ctrl+F5.
3. Dashboard → Edit → Add card → **BamFlow**, or add it as YAML (**Manual** card):

```yaml
type: custom:bamflow-card
height: 85vh  # optional, any CSS length
```

Details: [Dashboard card](bamflow/DOCS.md#dashboard-card).

## Documentation

| Document | Content |
|---|---|
| [bamflow/DOCS.md](bamflow/DOCS.md) | usage, configuration, entities, limitations |
| [bamflow/CHANGELOG.md](bamflow/CHANGELOG.md) | changes per version |
| [DESIGN.md](DESIGN.md) | architecture, repository layout, development, release |

## Disclaimer

- Unofficial project, not affiliated with, endorsed or supported by Bambu Lab, MakerWorld or Home Assistant. All product names and
  trademarks belong to their owners and are only used to describe compatibility.
- Use at your own risk, without warranty, see [LICENSE](LICENSE). BamFlow starts prints, heats, moves axes and can switch the
  power of the printer. Make sure that the plate is empty, and follow the safety instructions of the manufacturer, also for
  printing without supervision.
- Switching off after the print is a convenience function, not a safety device.
- Models from MakerWorld have their own licenses; check them before you share or sell models or prints.

## License

- BamFlow: MIT, see [LICENSE](LICENSE)
- BambuStudio: AGPL-3.0, not part of this repository. The image contains the official release
  [v02.09.02.65](https://github.com/bambulab/BambuStudio/releases/tag/v02.09.02.65)
  ([source code](https://github.com/bambulab/BambuStudio/tree/v02.09.02.65)); license and source reference in the image:
  `/usr/share/licenses/BambuStudio`
- three.js (3D preview): MIT, part of the image, license in `/opt/three/LICENSE`
