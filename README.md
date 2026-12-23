# BamFlow for Home Assistant

Home Assistant app (add-on repository): headless BambuStudio slicing of STL/3MF uploads and MakerWorld models with
system or Bambu-account synced presets; prints are sent through the Bambu Lab integration (ha-bambulab).

## Contents

- [Installation](#installation)
- [Repository layout](#repository-layout)
- [Architecture](#architecture)
- [Development](#development)
- [Release](#release)
- [Pinned components](#pinned-components)
- [License](#license)

## Installation

1. Settings → Apps → App store → ⋮ → Repositories → add the URL of this git repository.
2. Install **BamFlow**, start it, open it from the sidebar.

User documentation: [bamflow/DOCS.md](bamflow/DOCS.md).

## Repository layout

| Path | Content |
|---|---|
| `repository.yaml` | app repository metadata |
| `bamflow/config.yaml` | app manifest (ingress, HA API, MQTT, `/homeassistant` ro, `/media` rw) |
| `bamflow/Dockerfile` | Ubuntu 24.04, BambuStudio AppImage (SHA-256 checked), Python venv |
| `bamflow/app/main.py` | aiohttp web UI/API, job queue, select defaults |
| `bamflow/app/render.py` | plate picture for sliced files without one |
| `bamflow/app/profiles.py` | system preset index, flattening (inherits → include → own keys), `*_full` generation |
| `bamflow/app/tweaks.py` | process setting changes per job |
| `bamflow/app/slicer.py` | CLI call, 3MF info, slice report, `printer_model_id` patch |
| `bamflow/app/cloud.py` | Bambu login, synced presets, MakerWorld download |
| `bamflow/app/ha.py` | ha-bambulab printers/AMS, cache upload, FTPS fallback, print start |
| `bamflow/app/pipeline.py` | persistent print queue per printer, release, status tracking |
| `bamflow/app/applog.py` | app log file, slicer logs |
| `bamflow/app/mqtt.py` | MQTT Discovery entities |
| `bamflow/app/mesh.py` | 3MF plate geometry for the 3D preview |
| `bamflow/app/web/` | ingress page: `app.js`, `viewer.js` (3D preview), `gcode.js` (G-code parser), `i18n.js` (German texts), `style.css` |
| `bamflow/tests/` | unit, CLI integration and end-to-end tests |

## Architecture

| Step | Implementation |
|---|---|
| Printer data | `/homeassistant/.storage/core.config_entries`, `core.device_registry`, `core.entity_registry` (ha-bambulab entries) |
| AMS trays | tray/external spool entities of the printer's child devices, states via Supervisor API |
| Presets | system presets flattened to full configs; user presets as `from: User` with `inherits` = system parent (the CLI checks compatibility through it) |
| 3MF presets | the CLI resolves project presets in `resources/profiles/BBL/<type>_full/`, generated at image build |
| Slicing | `bambu-studio --slice <plate> --export-3mf`, one job at a time |
| Transfer | ha-bambulab media cache + `ensure_cache_file`; fallback implicit FTPS |
| Print | `bambu_lab.print_project_file` via Supervisor API |

## Development

Tests without the CLI run unit tests only; CLI and end-to-end tests run when BambuStudio is present.

```bash
cd bamflow
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest discover -s tests -t .

# with an extracted AppImage (Linux amd64)
./BambuStudio.AppImage --appimage-extract
.venv/bin/python -m app.profiles squashfs-root/resources/profiles
BAMBU_STUDIO=$PWD/squashfs-root/AppRun BAMBU_PROFILES=$PWD/squashfs-root/resources/profiles \
  .venv/bin/python -m unittest discover -s tests -t .
```

G-code parser (Node.js 22+): `node --test tests/gcode.test.mjs`

Image build:

```bash
docker build -t bamflow bamflow
docker run --rm bamflow /venv/bin/python -m unittest discover -s tests -t .
```

## Release

Version `X.Y.Z` in `bamflow/config.yaml`: Z is the normal step (fixes and features), Y large changes, X incompatible changes. Home Assistant offers an update when
it changes.

1. Set `version` in `bamflow/config.yaml` and add the section `## X.Y.Z` on top of `bamflow/CHANGELOG.md` (a test compares both).
2. Run the tests, commit, tag and push:

```bash
git tag vX.Y.Z
git push origin main vX.Y.Z
```

## Pinned components

| Component | Version | Pin |
|---|---|---|
| BambuStudio | v02.09.02.65 (Ubuntu 24.04 AppImage) | URL + SHA-256 in `Dockerfile` |
| Base image | `ubuntu:24.04` | tag |
| three.js (3D preview, MIT) | 0.188.0 | URL + SHA-256 in `Dockerfile` |
| Python packages | aiohttp 3.14.5, aiomqtt 2.5.1, numpy 2.3.5 (+ dependencies) | `requirements.txt` |
| ha-bambulab | v3.0.1 (tested with a P1S) | — |

## License

- BamFlow: MIT, see [LICENSE](LICENSE)
- BambuStudio: AGPL-3.0, not part of this repository, downloaded from its official release during the image build
