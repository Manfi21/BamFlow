# BamFlow for Home Assistant

![BamFlow](bamflow/logo.png)

Slice and print on a Bambu Lab printer from the browser or phone, without a PC. BamFlow runs BambuStudio inside
Home Assistant, queues the prints and starts them through the Bambu Lab integration
([ha-bambulab](https://github.com/greghesp/ha-bambulab)).

## Contents

- [Benefits](#benefits)
- [Features](#features)
- [How a print works](#how-a-print-works)
- [Requirements](#requirements)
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
| Home Assistant | sensors and buttons through MQTT for automations and notifications |
| Interface | German and English, light and dark, phone and desktop |

## How a print works

1. Upload a model or choose one from MakerWorld.
2. Check plate, filament and adjustments.
3. **Add to pipeline** or **Print now**.
4. BamFlow slices the model, sends it to the printer and starts it.
5. Clear the plate and confirm it; the next print starts.

## Requirements

- Home Assistant OS or Supervised on amd64 (BambuStudio has no Linux build for arm64)
- ha-bambulab 3.x with the printer set up locally
- Printer in LAN-only mode with Developer Mode
- Mosquitto broker app and MQTT integration
- Tested printer: P1S with AMS

## Installation

[![Add the repository to Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2FManfi21%2FBamFlow)

1. Use the button, or Settings → Apps → App store → ⋮ → Repositories → add `https://github.com/Manfi21/BamFlow`.
2. Install **BamFlow**. The image is built on the host, this takes some minutes.
3. Start it and open it from the sidebar.

## Dashboard card

The card shows the complete BamFlow page on a dashboard, for example next to the cards of ha-bambulab.
Setup: [Dashboard card](bamflow/DOCS.md#dashboard-card).

## Documentation

| Document | Content |
|---|---|
| [bamflow/DOCS.md](bamflow/DOCS.md) | usage, configuration, entities, limitations |
| [bamflow/CHANGELOG.md](bamflow/CHANGELOG.md) | changes per version |
| [DESIGN.md](DESIGN.md) | architecture, repository layout, development, release |

## License

- BamFlow: MIT, see [LICENSE](LICENSE)
- BambuStudio: AGPL-3.0, not part of this repository, downloaded from its official release during the image build
- Unofficial project, not affiliated with Bambu Lab
