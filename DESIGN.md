# BamFlow design

## Contents

- [Architecture](#architecture)
- [Repository layout](#repository-layout)
- [Development](#development)
- [Release](#release)
- [Pinned components](#pinned-components)

## Architecture

| Step | Implementation |
|---|---|
| Printer data | ha-bambulab entries of `/homeassistant/.storage/core.config_entries` (the API hides host and access code); device and entity registry over WebSocket |
| AMS trays | tray/external spool entities of the printer's child devices, states via Supervisor API |
| Presets | system presets flattened to full configs; user presets as `from: User` with `inherits` = system parent (the CLI checks compatibility through it) |
| 3MF presets | the CLI resolves project presets in `resources/profiles/BBL/<type>_full/`, generated at image build |
| Slicing | `bambu-studio --slice <plate> --export-3mf`, one job at a time |
| Slicing on another computer | HTTP with a shared key: `GET /info` (version, must be equal), `POST /slice` (multipart: job, model, flattened presets); the answer streams JSON lines with progress, then slicer log and sliced file. A closed connection stops the slicer |
| Transfer | ha-bambulab media cache + `ensure_cache_file`; fallback implicit FTPS |
| Print | `bambu_lab.print_project_file` via Supervisor API |

## Repository layout

| Path | Content |
|---|---|
| `repository.yaml` | app repository metadata |
| `.github/workflows/image.yml` | image for amd64 and arm64 at every version tag |
| `bamflow/config.yaml` | app manifest (ingress, HA API, MQTT, `/homeassistant` rw, `/media` rw) |
| `bamflow/icon.png`, `bamflow/logo.png` | app store pictures; icon source: `docs/images/icon.svg` |
| `bamflow/Dockerfile` | Ubuntu 24.04, BambuStudio AppImage (SHA-256 checked; on arm64 only its presets), Python venv; image of app and slicer service |
| `bamflow/app/main.py` | aiohttp web UI/API, job queue, select defaults |
| `bamflow/app/render.py` | plate picture for sliced files without one |
| `bamflow/app/profiles.py` | system preset index, flattening (inherits → include → own keys), `*_full` generation |
| `bamflow/app/tweaks.py` | process setting changes per job |
| `bamflow/app/slicer.py` | CLI call, 3MF info, slice report, `printer_model_id` patch |
| `bamflow/app/remote.py` | slicing on another computer: client and service (`python -m app.remote`) |
| `bamflow/app/cloud.py` | Bambu login, synced presets, MakerWorld download |
| `bamflow/app/ha.py` | ha-bambulab printers/AMS, cache upload, FTPS fallback, print start |
| `bamflow/app/ha_api.py` | WebSocket API of Home Assistant: registries, states |
| `bamflow/app/switches.py` | power plug and additional lights |
| `bamflow/app/files.py` | size limits, hard links |
| `bamflow/app/pipeline.py` | persistent print queue per printer, release, status tracking |
| `bamflow/app/notify.py` | phone notifications: events of ha-bambulab over WebSocket, release from the phone |
| `bamflow/app/applog.py` | app log file, slicer logs |
| `bamflow/app/mqtt.py` | MQTT Discovery entities |
| `bamflow/app/mesh.py` | 3MF plate geometry for the 3D preview |
| `bamflow/app/web/` | ingress page: `app.js`, `viewer.js` (3D preview), `gcode.js` (G-code parser), `i18n.js` (German texts), `style.css` |
| `bamflow/bamflow-card.js` | dashboard card: ingress session and frame for the web UI |
| `bamflow/app/card.py` | installs the dashboard card (option `install_card`) |
| `bamflow/tests/` | unit, CLI integration and end-to-end tests |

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

G-code parser and dashboard card (Node.js 22+): `node --test tests/*.test.mjs`

Image build:

```bash
docker build -t bamflow bamflow
docker run --rm bamflow /venv/bin/python -m unittest discover -s tests -t .
```

## Release

Version `X.Y.Z` in `bamflow/config.yaml`: Z is the normal step (fixes and features), Y large changes, X
incompatible changes. Home Assistant offers an update when it changes.

1. Set `version` in `bamflow/config.yaml` and add the section `## X.Y.Z` on top of `bamflow/CHANGELOG.md` and
   the version in the slicer service commands of `bamflow/DOCS.md` (a test compares them).
2. Run the tests, commit, tag and push:

```bash
git tag -a vX.Y.Z
git push origin vX.Y.Z   # .github/workflows/image.yml builds, tests and publishes ghcr.io/manfi21/bamflow:X.Y.Z
git push origin main     # after the workflow has finished: Home Assistant offers the update from now on
```

Before the release, as local app: copy `bamflow/` to `/local_apps` without the line `image:` in `config.yaml`; Home Assistant then
builds it itself. Backups of a local app contain its image.

With a new BambuStudio version: tag, file and both SHA-256 in `Dockerfile`, version in `README.md` (License) and below.

## Pinned components

| Component | Version | Pin |
|---|---|---|
| BambuStudio | v02.09.02.65 (Ubuntu 24.04 AppImage) | URL + SHA-256 in `Dockerfile` |
| Base image | `ubuntu:24.04` | tag |
| three.js (3D preview, MIT) | 0.188.0 | URL + SHA-256 in `Dockerfile` |
| Python packages | aiohttp 3.14.5, aiomqtt 2.5.1, numpy 2.3.5 (+ dependencies) | `requirements.txt` |
| ha-bambulab | v3.0.1 (tested with a P1S) | — |
