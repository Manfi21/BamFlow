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
- [License](#license)

## Benefits

| Situation | With BamFlow |
|---|---|
| Model found on the phone | search MakerWorld, slice and print from the same page |
| Several prints in a row | queue per printer; the next print starts after you confirm the empty plate |
| No PC with BambuStudio at hand | slicing runs on the Home Assistant host |
| Printer in LAN-only mode | prints are sent over the local network |
| Controls and slicing in different apps | BamFlow as a card next to the printer cards on one dashboard |

## Screenshots

| Model, filament and AMS tray | Print queue |
|---|---|
| <picture><source media="(prefers-color-scheme: light)" srcset="docs/images/print-light.png"><img src="docs/images/print.png" alt="Print tab with 3D preview and AMS trays"></picture> | <picture><source media="(prefers-color-scheme: light)" srcset="docs/images/pipeline-light.png"><img src="docs/images/pipeline.png" alt="Pipeline tab with running and waiting print"></picture> |

| Adjustments for one print | G-code in 3D |
|---|---|
| <picture><source media="(prefers-color-scheme: light)" srcset="docs/images/adjustments-light.png"><img src="docs/images/adjustments.png" alt="Adjustments with supports, walls and infill"></picture> | <picture><source media="(prefers-color-scheme: light)" srcset="docs/images/gcode-light.png"><img src="docs/images/gcode.png" alt="G-code preview by line type and layer"></picture> |

## Features

| Area | Functions |
|---|---|
| Models | STL and 3MF upload, MakerWorld search, link and favorites, 3D preview |
| Presets | BambuStudio system presets, own presets synced from the Bambu account, settings of a 3MF |
| Adjustments per print | supports, walls, infill, layer height, brim, raft, seam, ironing, fuzzy skin, vase mode |
| AMS | trays with type and color, suggested mapping, manual change |
| Copies | arranged automatically, further plates when needed |
| Print queue | one per printer, kept across restarts, stops after a failed print |
| Check before printing | G-code in 3D by layer, print time, filament use, slicer warnings |
| Filament library | spools of the Bambu account, warning when a spool does not hold enough |
| Notifications | print finished with a button for the next print, errors, pause, start; chosen in the app configuration |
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

The card shows the complete BamFlow page on a dashboard, for example next to the cards of ha-bambulab.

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

## License

- BamFlow: MIT, see [LICENSE](LICENSE)
- BambuStudio: AGPL-3.0, not part of this repository. The image contains the official release
  [v02.09.02.65](https://github.com/bambulab/BambuStudio/releases/tag/v02.09.02.65)
  ([source code](https://github.com/bambulab/BambuStudio/tree/v02.09.02.65)); license and source reference in the image:
  `/usr/share/licenses/BambuStudio`
- Unofficial project, not affiliated with Bambu Lab
