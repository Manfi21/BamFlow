"""Home Assistant side: ha-bambulab printers and AMS trays, transfer to the printer, print start."""

import asyncio
import contextlib
import ftplib
import hashlib
import json
import logging
import os
import re
import shutil
import socket
import ssl
import time
from collections.abc import Callable
from pathlib import Path

import aiohttp

from .ha_api import DOMAIN, find_printer_devices, get_config_entries, get_devices

STORAGE = Path(os.environ.get("HA_STORAGE", "/homeassistant/.storage"))
CACHE_ROOT = Path(os.environ.get("HA_CACHE_ROOT", "/media/ha-bambulab"))  # ha-bambulab file cache (v3.x): <media>/ha-bambulab/<serial>/prints
SUPERVISOR = "http://supervisor"
EXTERNAL = "external"
FTPS_CERT_DIR = Path(os.environ.get("BAMBU_DATA", "/data")) / "ftps_certs"
log = logging.getLogger(__name__)


def _cert_fingerprint(der_cert: bytes) -> str:
    """SHA256 fingerprint of a DER-encoded certificate."""
    return hashlib.sha256(der_cert).hexdigest()


def _load_trusted_fingerprint(host: str) -> str | None:
    """Load stored fingerprint for a host, if any."""
    FTPS_CERT_DIR.mkdir(parents=True, exist_ok=True)
    path = FTPS_CERT_DIR / f"{host}.sha256"
    if path.exists():
        return path.read_text().strip()
    return None


def _save_trusted_fingerprint(host: str, fingerprint: str) -> None:
    """Save fingerprint for a host (TOFU)."""
    FTPS_CERT_DIR.mkdir(parents=True, exist_ok=True)
    path = FTPS_CERT_DIR / f"{host}.sha256"
    path.write_text(fingerprint)


def _verify_tls_connection(ftp: ftplib.FTP_TLS, host: str) -> None:
    """Verify TLS connection using TOFU: trust on first use, then enforce same cert."""
    sock = ftp.sock
    if not isinstance(sock, ssl.SSLSocket):
        raise PrinterError("FTPS connection not encrypted")
    der_cert = sock.getpeercert(binary_form=True)
    if not der_cert:
        raise PrinterError("No peer certificate in FTPS connection")
    fingerprint = _cert_fingerprint(der_cert)
    trusted = _load_trusted_fingerprint(host)
    if trusted is None:
        # First connection: trust and store
        _save_trusted_fingerprint(host, fingerprint)
        log.info("FTPS TOFU: trusted certificate for %s (fingerprint %s...)", host, fingerprint[:16])
    elif trusted != fingerprint:
        raise PrinterError(f"FTPS certificate mismatch for {host}: expected {trusted[:16]}..., got {fingerprint[:16]}... (MitM?)")
    # else: matches, OK


class PrinterError(Exception):
    pass


class ConfirmError(PrinterError):
    """The user can confirm and repeat the request."""


def _storage(name: str) -> dict:
    return json.loads((STORAGE / name).read_text())["data"]


def _headers() -> dict:
    return {"Authorization": f"Bearer {os.environ.get('SUPERVISOR_TOKEN', '')}"}


async def printers() -> list[dict]:
    """Printers configured in ha-bambulab, with host, access code and HA device id."""
    # Try HA API first (stable, versioned)
    try:
        entries = await get_config_entries(DOMAIN)
        devices = await get_devices()
        return find_printer_devices(entries, devices)
    except Exception as err:
        log.warning("HA API printer discovery failed, falling back to storage: %s", err)
    # Fallback: direct storage read (deprecated)
    devices = _storage("core.device_registry")["devices"]
    result = []
    for entry in _storage("core.config_entries")["entries"]:
        serial = entry.get("data", {}).get("serial")
        if entry["domain"] != DOMAIN or not serial or entry.get("disabled_by"):
            continue
        device = next((d for d in devices if [DOMAIN, serial] in d["identifiers"]), None)
        if device is None:
            continue
        opts = entry.get("options", {})
        result.append({
            "serial": serial,
            "device_type": entry["data"].get("device_type", ""),
            "name": device.get("name_by_user") or opts.get("name") or device.get("name") or serial,
            "device_id": device["id"],
            "host": opts.get("host", ""),
            "access_code": opts.get("access_code", ""),
        })
    return result


def printers_sync() -> list[dict]:
    """Sync wrapper for printers() — for callers that can't await."""
    try:
        return asyncio.run(printers())
    except RuntimeError:
        # Already in event loop, run sync fallback
        devices = _storage("core.device_registry")["devices"]
        result = []
        for entry in _storage("core.config_entries")["entries"]:
            serial = entry.get("data", {}).get("serial")
            if entry["domain"] != DOMAIN or not serial or entry.get("disabled_by"):
                continue
            device = next((d for d in devices if [DOMAIN, serial] in d["identifiers"]), None)
            if device is None:
                continue
            opts = entry.get("options", {})
            result.append({
                "serial": serial,
                "device_type": entry["data"].get("device_type", ""),
                "name": device.get("name_by_user") or opts.get("name") or device.get("name") or serial,
                "device_id": device["id"],
                "host": opts.get("host", ""),
                "access_code": opts.get("access_code", ""),
            })
        return result


async def cloud_account() -> dict:
    """Bambu login stored by ha-bambulab, {} if it is set up for LAN only."""
    try:
        entries = await get_config_entries(DOMAIN)
        for entry in entries:
            opts = {**entry.get("data", {}), **entry.get("options", {})}
            if not entry.get("disabled_by") and opts.get("auth_token"):
                return {"token": opts["auth_token"], "email": opts.get("email", ""),
                        "region": "china" if opts.get("region") == "China" else "global"}
    except Exception as err:
        log.warning("HA API cloud_account failed, falling back to storage: %s", err)
    # Fallback: direct storage read
    for entry in _storage("core.config_entries")["entries"]:
        opts = {**entry.get("data", {}), **entry.get("options", {})}
        if entry["domain"] == DOMAIN and not entry.get("disabled_by") and opts.get("auth_token"):
            return {"token": opts["auth_token"], "email": opts.get("email", ""),
                    "region": "china" if opts.get("region") == "China" else "global"}
    return {}


def cloud_account_sync() -> dict:
    """Sync wrapper for cloud_account() — for callers that can't await."""
    # Check if we're already in an event loop first
    try:
        asyncio.get_running_loop()
        # Already in event loop - use storage fallback directly
        for entry in _storage("core.config_entries")["entries"]:
            opts = {**entry.get("data", {}), **entry.get("options", {})}
            if entry["domain"] == DOMAIN and not entry.get("disabled_by") and opts.get("auth_token"):
                return {"token": opts["auth_token"], "email": opts.get("email", ""),
                        "region": "china" if opts.get("region") == "China" else "global"}
        return {}
    except RuntimeError:
        # No event loop running - safe to use asyncio.run()
        return asyncio.run(cloud_account())


def printer(serial: str) -> dict:
    found = next((p for p in printers_sync() if p["serial"] == serial), None)
    if found is None:
        raise PrinterError(f"printer {serial} not found in ha-bambulab")
    return found


async def trays(serial: str) -> list[dict]:
    """AMS trays and external spools of a printer with their print slot (ams_mapping value)."""
    # Try HA API first
    try:
        devices = await get_devices()
        entities = await get_entities()
    except Exception as err:
        log.warning("HA API trays failed, falling back to storage: %s", err)
        devices = _storage("core.device_registry")["devices"]
        entities = _storage("core.entity_registry")["entities"]

    root = next((d for d in devices if [DOMAIN, serial] in d.get("identifiers", [])), None)
    if root is None:
        raise PrinterError(f"printer {serial} not found in ha-bambulab")
    children = {d["id"]: d for d in devices if d.get("via_device_id") == root["id"]}
    tray_entities = [
        e for e in entities
        if e.get("platform") == DOMAIN and e.get("device_id") in children and not e.get("disabled_by")
    ]
    result = []
    async with aiohttp.ClientSession(headers=_headers(), timeout=aiohttp.ClientTimeout(total=20)) as s:
        for e in tray_entities:
            slot = _slot(e["unique_id"], children[e["device_id"]])
            if slot is None:
                continue
            async with s.get(f"{SUPERVISOR}/core/api/states/{e['entity_id']}") as r:
                if r.status != 200:
                    continue
                attrs = (await r.json()).get("attributes", {})
            remain = attrs.get("remain")
            result.append({
                "slot": slot,
                "label": "External" if slot == EXTERNAL else _slot_label(slot),
                "type": attrs.get("type", ""),
                "color": (attrs.get("color") or "")[:7],
                "name": attrs.get("name", ""),
                "filament_id": attrs.get("filament_id") or "",
                "empty": bool(attrs.get("empty")),
                "active": bool(attrs.get("active")),
                # Only spools with RFID report a level.
                "remain": remain if attrs.get("remain_enabled") and isinstance(remain, int) and remain >= 0 else None,
            })
    return sorted(result, key=lambda t: (t["slot"] == EXTERNAL, t["slot"] if t["slot"] != EXTERNAL else 0))


async def _sensors(serial: str, keys: tuple) -> dict[str, dict]:
    """HA states of ha-bambulab printer sensors by key; missing or disabled sensors are left out."""
    wanted = {f"{serial}_{key}": key for key in keys}
    # Try HA API first
    try:
        entities_all = await get_entities()
    except Exception as err:
        log.warning("HA API _sensors failed, falling back to storage: %s", err)
        entities_all = _storage("core.entity_registry")["entities"]

    entities = {wanted[e["unique_id"]]: e["entity_id"] for e in entities_all
                if e.get("platform") == DOMAIN and e["unique_id"] in wanted and not e.get("disabled_by")
                and not e["entity_id"].startswith("switch.")}  # the camera switch has the unique_id of the camera

    async def read(s, entity_id):
        async with s.get(f"{SUPERVISOR}/core/api/states/{entity_id}") as r:
            return await r.json() if r.status == 200 else {"state": "unknown"}

    async with aiohttp.ClientSession(headers=_headers(), timeout=aiohttp.ClientTimeout(total=20)) as s:
        return dict(zip(entities, await asyncio.gather(*(read(s, e) for e in entities.values()))))


def status_entity(serial: str) -> str | None:
    # Try HA API first
    try:
        entities_all = asyncio.run(get_entities())
    except Exception:
        entities_all = _storage("core.entity_registry")["entities"]
    return next((e["entity_id"] for e in entities_all if e.get("platform") == DOMAIN
                 and e["unique_id"] == f"{serial}_print_status" and not e.get("disabled_by")), None)


def app_slug() -> str:
    return socket.gethostname().replace("-", "_")


async def picture(serial: str, live: bool) -> str | None:
    """Path of a camera snapshot (live) or the cover image, as the companion app loads it."""
    sensors = await _sensors(serial, ("camera", "cover_image") if live else ("cover_image",))
    if camera := sensors.get("camera", {}).get("entity_id"):
        try:
            return await _snapshot(serial, camera)
        except (OSError, aiohttp.ClientError, PrinterError) as err:  # TimeoutError is an OSError
            log.warning("no camera snapshot, cover image used: %s", err or type(err).__name__)
    cover = sensors.get("cover_image", {})
    if cover.get("entity_id") and cover["state"] not in ("unavailable", "unknown"):
        return f"/api/image_proxy/{cover['entity_id']}"
    return None


async def _snapshot(serial: str, camera: str) -> str:
    """Saved in the media folder: both phone systems load it from there, only with a login. Keeps one per printer."""
    async with aiohttp.ClientSession(headers=_headers(), timeout=aiohttp.ClientTimeout(total=20)) as s:
        async with s.get(f"{SUPERVISOR}/core/api/camera_proxy/{camera}") as r:
            data = await r.read()
            # The camera entity is available even if the printer sends no pictures.
            if r.status != 200 or not data:
                raise PrinterError(f"{camera}: HTTP {r.status}, {len(data)} bytes")
    folder = CACHE_ROOT.parent / "bamflow"
    folder.mkdir(exist_ok=True)
    file = folder / f"{serial}-{time.time_ns()}.jpg"  # new name: phones keep pictures by address
    file.write_bytes(data)
    for old in folder.glob(f"{serial}-*.jpg"):
        if old != file:
            old.unlink(missing_ok=True)
    return f"/media/local/bamflow/{file.name}"


def language() -> str:
    return _storage("core.config").get("language", "en")


async def print_status(serial: str) -> str:
    """Printer state from ha-bambulab (idle, prepare, running, pause, finish, failed, offline, ...)."""
    sensors = await _sensors(serial, ("print_status",))
    if not sensors:
        raise PrinterError("print status sensor of ha-bambulab not found or disabled")
    return sensors["print_status"]["state"]


LOCK_SENSORS = ("mqtt_encryption", "developer_lan_mode")


def _locked(sensors: dict[str, dict]) -> bool:
    """Firmware with authorization control and developer mode off: ha-bambulab drops commands but HA reports success."""
    return [sensors.get(k, {}).get("state") for k in LOCK_SENSORS] == ["on", "off"]


async def control_locked(serial: str) -> bool:
    return _locked(await _sensors(serial, LOCK_SENSORS))


async def live_status(serial: str) -> dict:
    """Values for the status card; None where HA has no value."""
    keys = ("print_status", "print_progress", "remaining_time", "current_layer", "total_layers", "subtask_name",
            "nozzle_temp", "bed_temp")
    sensors = await _sensors(serial, keys + LOCK_SENSORS)
    result: dict = {"locked": _locked(sensors)}
    for key in keys:
        state = sensors.get(key, {}).get("state")
        result[key] = None if state in (None, "unknown", "unavailable", "") else state
    if result["remaining_time"] is not None:
        # HA shows the sensor in hours by default, the user can select another unit.
        unit = sensors["remaining_time"].get("attributes", {}).get("unit_of_measurement", "min")
        result["remaining_s"] = round(float(result["remaining_time"]) * {"s": 1, "min": 60, "h": 3600, "d": 86400}[unit])
    del result["remaining_time"]
    return result


def _slot(unique_id: str, device: dict) -> int | str | None:
    """Flat slot as in ha-bambulab: AMS unit*4 + tray, AMS HT units from 16 on."""
    if unique_id.endswith("_external_spool") and "_ExternalSpool_" in unique_id:
        return EXTERNAL  # main external spool only; the dual-nozzle deputy spool is not offered
    tray = re.search(r"_AMS_.+_tray_([1-9])$", unique_id)
    unit = re.search(r"_AMS_(\d+)$", device.get("name") or "")
    if not tray or not unit:
        return None
    n = int(unit.group(1))
    return 16 + (n - 128) if n >= 128 else (n - 1) * 4 + int(tray.group(1)) - 1


def _slot_label(slot: int) -> str:
    return f"AMS HT {slot - 15}" if slot >= 16 else f"AMS {slot // 4 + 1} / {slot % 4 + 1}"


def suggest_mapping(filaments: list[dict], available: list[dict]) -> list:
    """Per project filament: tray with the same type and nearest color, else same type, else None."""
    trays_ok = [t for t in available if not t["empty"] and t["type"]]
    result = []
    for f in filaments:
        same = [t for t in trays_ok if t["type"].upper() == (f.get("type") or "").upper()]
        best = min(same, key=lambda t: _color_distance(t["color"], f.get("color", "")), default=None)
        result.append(best["slot"] if best else None)
    return result


def _color_distance(a: str, b: str) -> int:
    try:
        ca = [int(a[i:i + 2], 16) for i in (1, 3, 5)]
        cb = [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    except ValueError:
        return 3 * 255 ** 2
    return sum((x - y) ** 2 for x, y in zip(ca, cb))


def ams_arguments(mapping: list, used_ids: list[int]) -> tuple[bool, str]:
    """use_ams and ams_mapping for print_project_file; mapping is indexed by filament id - 1."""
    used = [mapping[i - 1] if i - 1 < len(mapping) else None for i in used_ids]
    if any(s is None for s in used):
        raise PrinterError("every used filament needs a tray")
    if all(s == EXTERNAL for s in used):
        return False, "0"
    if EXTERNAL in used:
        # shortcut: the external spool id inside ams_mapping is not verified, mixed prints are refused
        raise PrinterError("mixing external spool and AMS is not supported")
    values = [str(mapping[i]) if (i + 1) in used_ids else "-1" for i in range(len(mapping))]
    return True, ",".join(values)


def used_trays(item: dict, available: list[dict]) -> list[tuple[dict, dict]]:
    """(filament, tray) pairs of a print."""
    trays_by_slot = {t["slot"]: t for t in available}
    slots = item["ams_mapping"].split(",")
    pairs = [(f, trays_by_slot.get(int(slots[f["id"] - 1]) if item["use_ams"] else EXTERNAL)) for f in item.get("filaments", [])]
    return [(f, t) for f, t in pairs if t]


def check_materials(used: list[tuple[dict, dict]]) -> None:
    """Trays without a type are not checked."""
    wrong = [f"sliced for {f['type']}, but {t['label']} holds {t['type']}" for f, t in used
             if f["type"] and t["type"] and f["type"].upper() != t["type"].upper()]
    if wrong:
        raise ConfirmError("; ".join(wrong))


# --- transfer and print ----------------------------------------------------------------------------------------

@contextlib.asynccontextmanager
async def websocket():
    """Authenticated WebSocket connection to Home Assistant."""
    async with aiohttp.ClientSession() as s, s.ws_connect(f"{SUPERVISOR}/core/websocket", heartbeat=30) as ws:
        await ws.receive_json()
        await ws.send_json({"type": "auth", "access_token": os.environ.get("SUPERVISOR_TOKEN", "")})
        await ws.receive_json()
        yield ws


async def _watch_upload(name: str, on_progress: Callable[[int], None]) -> None:
    """Report the upload progress events of ha-bambulab for a file; without them only the display is missing."""
    try:
        async with websocket() as ws:
            await ws.send_json({"id": 1, "type": "subscribe_events", "event_type": "bambu_upload_progress"})
            async for message in ws:
                data = message.json().get("event", {}).get("data", {})
                if data.get("filename") == name and data.get("total"):
                    on_progress(min(100, data["bytes_sent"] * 100 // data["total"]))
    except (aiohttp.ClientError, TypeError, ValueError) as err:
        log.warning("no upload progress: %s", err)


async def upload(p: dict, local: Path, name: str, on_progress: Callable[[int], None]) -> str:
    """Put the file on the printer: via the ha-bambulab media cache, else own FTPS upload. Returns the method."""
    cache_dir = CACHE_ROOT / p["serial"] / "prints"
    cache_file = cache_dir / name
    if CACHE_ROOT.is_dir():
        cache_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(local, cache_file)
        body = {"serial": p["serial"], "cache_path": f"{p['serial']}/prints/{name}", "expected_size": local.stat().st_size}
        watch = asyncio.create_task(_watch_upload(name, on_progress))
        try:
            async with aiohttp.ClientSession(headers=_headers(), timeout=aiohttp.ClientTimeout(total=900)) as s:
                async with s.post(f"{SUPERVISOR}/core/api/{DOMAIN}/ensure_cache_file", json=body) as r:
                    text = await r.text()
            if r.status == 200 and json.loads(text).get("status") in ("uploaded", "present"):
                return "ha-bambulab"
            reason = f"HTTP {r.status} {text[:200]}"
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            reason = str(err) or type(err).__name__
        finally:
            watch.cancel()
            # Clean up cache file on failure
            cache_file.unlink(missing_ok=True)
        log.warning("upload via ha-bambulab failed (%s), trying FTPS", reason)
    if not p["host"] or not p["access_code"]:
        raise PrinterError("no printer host/access code in ha-bambulab for FTPS upload")
    await asyncio.to_thread(ftps_upload, p["host"], p["access_code"], local, name, on_progress)
    return "ftps"


async def start_print(p: dict, filepath: str, plate: int, use_ams: bool, ams_mapping: str, options: dict) -> None:
    data = {
        "device_id": p["device_id"],
        "filepath": filepath,
        "plate": plate,
        "use_ams": use_ams,
        "ams_mapping": ams_mapping,
        # The integration defaults missing flags to False, so all are sent explicitly.
        "timelapse": bool(options.get("timelapse", False)),
        "bed_leveling": bool(options.get("bed_leveling", True)),
        "flow_cali": bool(options.get("flow_cali", True)),
        "vibration_cali": bool(options.get("vibration_cali", True)),
        "layer_inspect": bool(options.get("layer_inspect", True)),
    }
    async with aiohttp.ClientSession(headers=_headers()) as s:
        async with s.post(f"{SUPERVISOR}/core/api/services/{DOMAIN}/print_project_file", json=data) as r:
            if r.status != 200:
                raise PrinterError(f"print_project_file: HTTP {r.status} {(await r.text())[:300]}")


async def notify(name: str, data: dict) -> None:
    async with aiohttp.ClientSession(headers=_headers(), timeout=aiohttp.ClientTimeout(total=20)) as s:
        async with s.post(f"{SUPERVISOR}/core/api/services/notify/{name}", json=data) as r:
            if r.status != 200:
                raise PrinterError(f"notify.{name}: HTTP {r.status} {(await r.text())[:200]}")


async def mqtt_credentials() -> dict:
    async with aiohttp.ClientSession(headers=_headers()) as s, s.get(f"{SUPERVISOR}/services/mqtt") as r:
        if r.status != 200:
            raise PrinterError("MQTT service not available (Mosquitto broker app installed?)")
        return (await r.json())["data"]


class _ImplicitFTPS(ftplib.FTP_TLS):
    """Implicit FTPS (port 990) as used by Bambu printers."""

    def __init__(self, context: ssl.SSLContext):
        super().__init__(context=context)
        self._sock = None

    @property
    def sock(self):
        return self._sock

    @sock.setter
    def sock(self, value):
        if value is not None and not isinstance(value, ssl.SSLSocket):
            value = self.context.wrap_socket(value)
        self._sock = value

    def ntransfercmd(self, cmd, rest=None):
        conn, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        if self._prot_p:
            # The printer requires TLS session reuse on the data connection.
            conn = self.context.wrap_socket(conn, server_hostname=self.host, session=self.sock.session)
        return conn, size

    def storbinary(self, cmd, fp, blocksize=65536, callback=None, rest=None):
        self.voidcmd("TYPE I")
        with self.transfercmd(cmd, rest) as conn:
            while buf := fp.read(blocksize):
                conn.sendall(buf)
            # close_notify is required by strict servers, but the printer may never answer it: bounded wait.
            conn.settimeout(5)
            try:
                conn.unwrap()
            except (OSError, ssl.SSLError):
                pass
        return self.voidresp()


def ftps_upload(host: str, access_code: str, local: Path, name: str, on_progress: Callable[[int], None]) -> None:
    ctx = ssl.create_default_context()
    # TOFU: require valid cert chain (self-signed OK), verify after connect
    ctx.check_hostname = False  # printer cert CN may not match IP
    ctx.verify_mode = ssl.CERT_REQUIRED
    ftp = _ImplicitFTPS(ctx)
    try:
        ftp.connect(host, 990, timeout=30)
        _verify_tls_connection(ftp, host)
        ftp.login("bblp", access_code)
        ftp.prot_p()
        with local.open("rb") as f:
            size = local.stat().st_size
            ftp.storbinary(f"STOR /{name}", f, callback=lambda _: on_progress(f.tell() * 100 // size))
    finally:
        try:
            ftp.quit()
        except (ftplib.Error, OSError):
            ftp.close()
