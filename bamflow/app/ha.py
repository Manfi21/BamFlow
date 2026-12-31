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
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import aiohttp

from . import files
from .ha_api import DOMAIN, PrinterError, find_printer_devices, get_devices, get_entities, get_states, websocket, _supervisor_url

STORAGE = Path(os.environ.get("HA_STORAGE", "/homeassistant/.storage"))
CACHE_ROOT = Path(os.environ.get("HA_CACHE_ROOT", "/media/ha-bambulab"))  # ha-bambulab file cache (v3.x): <media>/ha-bambulab/<serial>/prints
EXTERNAL = "external"
FTPS_PORT = 990
FTPS_CERT_DIR = Path(os.environ.get("BAMBU_DATA", "/data")) / "ftps_certs"
log = logging.getLogger(__name__)


def _cert_fingerprint(der_cert: bytes) -> str:
    """SHA256 fingerprint of a DER-encoded certificate."""
    return hashlib.sha256(der_cert).hexdigest()


def _load_trusted_fingerprint(serial: str) -> str | None:
    """Load stored fingerprint for a printer, if any."""
    FTPS_CERT_DIR.mkdir(parents=True, exist_ok=True)
    path = FTPS_CERT_DIR / f"{serial}.sha256"
    if path.exists():
        return path.read_text().strip()
    return None


def _save_trusted_fingerprint(serial: str, fingerprint: str) -> None:
    """Save fingerprint for a printer (TOFU)."""
    FTPS_CERT_DIR.mkdir(parents=True, exist_ok=True)
    path = FTPS_CERT_DIR / f"{serial}.sha256"
    path.write_text(fingerprint)


def _verify_tls_connection(ftp: ftplib.FTP_TLS, serial: str) -> None:
    """Verify TLS connection using TOFU: trust on first use, then enforce same cert."""
    sock = ftp.sock
    if not isinstance(sock, ssl.SSLSocket):
        raise PrinterError("FTPS connection not encrypted")
    der_cert = sock.getpeercert(binary_form=True)
    if not der_cert:
        raise PrinterError("No peer certificate in FTPS connection")
    fingerprint = _cert_fingerprint(der_cert)
    trusted = _load_trusted_fingerprint(serial)
    if trusted is None:
        # First connection: trust and store
        _save_trusted_fingerprint(serial, fingerprint)
        log.info("FTPS TOFU: trusted certificate for %s (fingerprint %s...)", serial, fingerprint[:16])
    elif trusted != fingerprint:
        raise PrinterError(f"FTPS certificate mismatch for {serial}: expected {trusted[:16]}..., got {fingerprint[:16]}... (MitM?)")
    # else: matches, OK


class ConfirmError(PrinterError):
    """The user can confirm and repeat the request."""


def _storage(name: str) -> dict:
    return json.loads((STORAGE / name).read_text())["data"]


def _config_entries() -> list[dict]:
    """HA's API strips config entry data/options (serial, host, access_code), so read them from .storage."""
    return _storage("core.config_entries")["entries"]


def _headers() -> dict:
    return {"Authorization": f"Bearer {os.environ.get('SUPERVISOR_TOKEN', '')}"}


async def printers() -> list[dict]:
    """Printers configured in ha-bambulab, with host, access code and HA device id."""
    entries = [e for e in _config_entries() if e["domain"] == DOMAIN and not e.get("disabled_by")]
    devices = await get_devices()
    return find_printer_devices(entries, devices)


def printers_sync() -> list[dict]:
    """Sync variant for callers that can't await."""
    entries = [e for e in _config_entries() if e["domain"] == DOMAIN and not e.get("disabled_by")]
    return find_printer_devices(entries, _storage("core.device_registry")["devices"])


def cloud_account_sync() -> dict:
    """Bambu login stored by ha-bambulab, {} if it is set up for LAN only."""
    for entry in _config_entries():
        opts = {**entry.get("data", {}), **entry.get("options", {})}
        if entry["domain"] == DOMAIN and not entry.get("disabled_by") and opts.get("auth_token"):
            return {"token": opts["auth_token"], "email": opts.get("email", ""),
                    "region": "china" if opts.get("region") == "China" else "global"}
    return {}


def printer(serial: str) -> dict:
    found = next((p for p in printers_sync() if p["serial"] == serial), None)
    if found is None:
        raise PrinterError(f"printer {serial} not found in ha-bambulab")
    return found


async def trays(serial: str) -> list[dict]:
    """AMS trays and external spools of a printer with their print slot (ams_mapping value)."""
    devices = await get_devices()
    entities = await get_entities()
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
            async with s.get(f"{_supervisor_url()}/core/api/states/{e['entity_id']}") as r:
                if r.status != 200:
                    continue
                attrs = (await r.json()).get("attributes", {})
            remain = attrs.get("remain")
            result.append({
                "slot": slot,
                "entity_id": e["entity_id"],
                "device_id": e["device_id"],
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


async def _entity(serial: str, key: str, domain: str | None = None) -> str | None:
    """Entity id of an ha-bambulab entity by unique_id <serial>_<key>, optionally restricted to a domain."""
    uid = f"{serial}_{key}"
    return next((e["entity_id"] for e in await get_entities()
                 if e.get("platform") == DOMAIN and e["unique_id"] == uid and not e.get("disabled_by")
                 and (domain is None or e["entity_id"].startswith(f"{domain}."))), None)


async def _sensors(serial: str, keys: tuple, domains: dict[str, str] | None = None) -> dict[str, dict]:
    """HA states of ha-bambulab printer entities by key; missing or disabled entities are left out."""
    wanted = {f"{serial}_{key}": key for key in keys}
    entities_all = await get_entities()
    entities = {}
    for e in entities_all:
        if e.get("platform") != DOMAIN or e["unique_id"] not in wanted or e.get("disabled_by"):
            continue
        key = wanted[e["unique_id"]]
        domain = (domains or {}).get(key)
        # The camera switch shares the camera's unique_id; without an explicit domain, prefer the sensor/camera entity.
        if domain is None and e["entity_id"].startswith("switch."):
            continue
        if domain and not e["entity_id"].startswith(f"{domain}."):
            continue
        entities[key] = e["entity_id"]

    async def read(s, entity_id):
        async with s.get(f"{_supervisor_url()}/core/api/states/{entity_id}") as r:
            return await r.json() if r.status == 200 else {"state": "unknown"}

    async with aiohttp.ClientSession(headers=_headers(), timeout=aiohttp.ClientTimeout(total=20)) as s:
        return dict(zip(entities, await asyncio.gather(*(read(s, e) for e in entities.values()))))


async def status_entity(serial: str) -> str | None:
    return await _entity(serial, "print_status", "sensor")


async def sensor_entity(serial: str, key: str) -> str | None:
    return await _entity(serial, key, "sensor")


async def after_last_layer(serial: str) -> bool:
    """The printer is still working, but no further layer comes."""
    sensors = await _sensors(serial, ("print_status", "current_layer", "total_layers"))
    try:
        layer, total = (float(sensors[k]["state"]) for k in ("current_layer", "total_layers"))
    except (KeyError, ValueError):  # missing, unknown
        return False
    return sensors.get("print_status", {}).get("state") == "running" and layer >= total > 0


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
        async with s.get(f"{_supervisor_url()}/core/api/camera_proxy/{camera}") as r:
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


STATUS_KEYS = ("print_status", "print_progress", "remaining_time", "current_layer", "total_layers", "subtask_name",
               "nozzle_temp", "target_nozzle_temp", "bed_temp", "target_bed_temp", "gcode_file", "print_weight",
               "print_length", "end_time", "wifi_signal", "hms", "print_error", "stage",
               "nozzle_diameter", "nozzle_type", "print_bed_type", "speed_profile", "sdcard_status",
               "total_usage_hours", "aux_fan_speed", "cooling_fan_speed", "chamber_fan_speed", "heatbreak_fan_speed",
               "ip_address")


async def ams_climate(serial: str) -> list[dict]:
    """Humidity and temperature of the AMS units, labeled as in trays()."""
    devices = await get_devices()
    root = next((d for d in devices if [DOMAIN, serial] in d.get("identifiers", [])), None)
    units = {d["id"]: int(m[1]) for d in devices if root and d.get("via_device_id") == root["id"]
             and (m := re.search(r"_AMS_(\d+)$", d.get("name") or ""))}
    found = [(units[e["device_id"]], m[1], e["entity_id"]) for e in await get_entities()
             if e.get("platform") == DOMAIN and e.get("device_id") in units and not e.get("disabled_by")
             and (m := re.search(r"_AMS_.+_(humidity|temperature)$", e["unique_id"]))]
    result: dict[int, dict] = {}

    async def read(s, entity_id):
        async with s.get(f"{_supervisor_url()}/core/api/states/{entity_id}") as r:
            return (await r.json())["state"] if r.status == 200 else None

    async with aiohttp.ClientSession(headers=_headers(), timeout=aiohttp.ClientTimeout(total=20)) as s:
        states = await asyncio.gather(*(read(s, entity_id) for _, _, entity_id in found))
        for (n, key, _), state in zip(found, states):
            unit = result.setdefault(n, {"label": f"AMS HT {n - 127}" if n >= 128 else f"AMS {n}"})
            with contextlib.suppress(TypeError, ValueError):  # unknown, unavailable
                unit[key] = float(state)
    return [result[n] for n in sorted(result)]


async def live_status(serial: str) -> dict:
    """Values for the printer card; None where HA has no value."""
    sensors = await _sensors(serial, STATUS_KEYS + LOCK_SENSORS + ("camera", "chamber_light", "Speed", "printable_objects", "skipped_objects"),
                             {"camera": "switch", "chamber_light": "light", "Speed": "select"})
    objects, skipped = (sensors.get(k, {}).get("attributes", {}).get("objects") or {} for k in ("printable_objects", "skipped_objects"))
    result: dict = {"locked": _locked(sensors),
                    "objects": [{"id": str(i), "name": name, "skipped": str(i) in map(str, skipped)} for i, name in objects.items()],
                    "camera_on": sensors.get("camera", {}).get("state") == "on",
                    "light_on": sensors.get("chamber_light", {}).get("state") == "on",
                    "ams": await ams_climate(serial),
                    "speed": None if (speed := sensors.get("Speed", {}).get("state")) in ("unknown", "unavailable") else speed,
                    "speed_options": sensors.get("Speed", {}).get("attributes", {}).get("options") or []}
    for key in STATUS_KEYS:
        state = sensors.get(key, {}).get("state")
        result[key] = None if state in (None, "unknown", "unavailable", "") else state
    # Compute remaining_s from remaining_time if available
    if result["remaining_time"] is not None:
        # HA shows the sensor in hours by default, the user can select another unit.
        rt_sensor = sensors.get("remaining_time", {})
        unit = rt_sensor.get("attributes", {}).get("unit_of_measurement", "min")
        try:
            result["remaining_s"] = round(float(result["remaining_time"]) * {"s": 1, "min": 60, "h": 3600, "d": 86400}[unit])
        except (ValueError, KeyError, TypeError):
            result["remaining_s"] = None
    else:
        result["remaining_s"] = None
    del result["remaining_time"]
    return result


async def camera_image(serial: str, live: bool = False) -> bytes | None:
    """Picture of the live camera or the cover image, proxied through HA (None if unavailable)."""
    domain, key = ("camera", "camera") if live else ("image", "cover_image")
    if not (entity := await _entity(serial, key, domain)):
        return None
    try:
        async with aiohttp.ClientSession(headers=_headers(), timeout=aiohttp.ClientTimeout(total=15)) as s:
            async with s.get(f"{_supervisor_url()}/core/api/{domain}_proxy/{entity}") as r:
                return await r.read() or None if r.status == 200 else None
    except (OSError, aiohttp.ClientError):
        return None


# action -> (domain, unique_id key, service, payload field)
CONTROL_ACTIONS = {
    "pause": ("button", "pause", "press", None),
    "refresh": ("button", "refresh", "press", None),
    "resume": ("button", "resume", "press", None),
    "stop": ("button", "stop", "press", None),
    "light_on": ("light", "chamber_light", "turn_on", None),
    "light_off": ("light", "chamber_light", "turn_off", None),
    "camera_on": ("switch", "camera", "turn_on", None),
    "camera_off": ("switch", "camera", "turn_off", None),
    "nozzle_temp": ("number", "target_nozzle_temperature", "set_value", "value"),
    "bed_temp": ("number", "target_bed_temperature", "set_value", "value"),
    "speed": ("select", "Speed", "select_option", "option"),
    "cooling_fan": ("fan", "cooling_fan", "set_percentage", "percentage"),
    "aux_fan": ("fan", "aux_fan", "set_percentage", "percentage"),
    "chamber_fan": ("fan", "chamber_fan", "set_percentage", "percentage"),
}


FREE = ("idle", "finish", "failed")
# action -> printer states in which it is allowed: moving the head or the filament would ruin a running print
TOOLS = {
    "home": FREE, "move": FREE, "rfid": FREE, "filament": FREE,
    "extrude": (*FREE, "pause"), "load": (*FREE, "pause"), "unload": (*FREE, "pause"),
    "load_done": (*FREE, "pause", "running", "prepare"), "load_retry": (*FREE, "pause", "running", "prepare"),
    "skip": ("running", "pause"),
}
MIN_EXTRUDE_C = 170  # as ha-bambulab, which only logs the refusal


async def _tool(serial: str, action: str, value: dict) -> None:
    """Services of ha-bambulab for axes, filament and objects."""
    p = printer(serial)
    if (status := await print_status(serial)) not in TOOLS[action]:
        raise PrinterError(f"{p['name']} is not ready (status: {status})")
    target = {"device_id": p["device_id"]}
    if action in ("load", "unload", "rfid", "filament"):
        tray = next((t for t in await trays(serial) if t["slot"] == value.get("slot")), None)
        if tray is None:
            raise PrinterError("tray not found")
        target = {"device_id": tray["device_id"]} if action == "unload" else {"entity_id": tray["entity_id"]}
    if action == "home":
        service, data = "move_axis", {"axis": "Home"}
    elif action == "move":
        axis, distance = value.get("axis"), int(str(value.get("distance")))
        if axis not in ("X", "Y", "Z") or not 1 <= abs(distance) <= 100:
            raise PrinterError("invalid move")
        service, data = "move_axis", {"axis": axis, "distance": distance}
    elif action == "extrude":
        nozzle = (await _sensors(serial, ("nozzle_temp",))).get("nozzle_temp", {}).get("state")
        with contextlib.suppress(TypeError, ValueError):  # unknown: ha-bambulab checks it too
            if float(nozzle) < MIN_EXTRUDE_C:
                raise PrinterError(f"the nozzle needs at least {MIN_EXTRUDE_C} °C")
        service, data = "extrude_retract", {"type": "Retract" if value.get("retract") else "Extrude"}
    elif action == "filament":
        filament, color = value.get("filament"), str(value.get("color"))  # filament: entry of Profiles.filaments
        if not filament or not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            raise PrinterError("invalid filament")
        service, data = "set_filament", {"tray_info_idx": filament["id"], "tray_type": filament["type"], "tray_color": color[1:].upper() + "FF",
                                         "nozzle_temp_min": filament["low"], "nozzle_temp_max": filament["high"]}
    elif action == "skip":
        ids = [str(i) for i in value.get("objects") or []]
        if not ids or not all(i.isdecimal() for i in ids):
            raise PrinterError("no objects chosen")
        service, data = "skip_objects", {"objects": ",".join(ids)}
    else:
        service, data = {"load": "load_filament", "unload": "unload_filament", "rfid": "read_rfid",
                         "load_done": "done_load_filament", "load_retry": "retry_load_filament"}[action], {}
    await _call_service(DOMAIN, service, target | data)


async def _call_service(domain: str, service: str, body: dict) -> None:
    async with aiohttp.ClientSession(headers=_headers(), timeout=aiohttp.ClientTimeout(total=20)) as s:
        # HA refuses services that always answer without this parameter.
        query = "?return_response" if service == "extrude_retract" else ""
        async with s.post(f"{_supervisor_url()}/core/api/services/{domain}/{service}{query}", json=body) as r:
            if r.status != 200:
                raise PrinterError(f"{service} failed: HTTP {r.status} {(await r.text())[:200]}")


async def control(serial: str, action: str, value=None) -> None:
    """Control a printer through the entities and services of ha-bambulab."""
    if action in TOOLS:
        return await _tool(serial, action, value if isinstance(value, dict) else {})
    if action not in CONTROL_ACTIONS:
        raise PrinterError(f"unknown printer action: {action}")
    domain, key, service, field = CONTROL_ACTIONS[action]
    entity = await _entity(serial, key, domain)
    if not entity:
        raise PrinterError(f"{action} entity of {serial} not found or disabled")
    body = {"entity_id": entity}
    if field:
        if value is None or value == "":
            raise PrinterError(f"{action} needs a value")
        body[field] = value
    await _call_service(domain, service, body)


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
        await asyncio.to_thread(shutil.copyfile, local, cache_file)
        body = {"serial": p["serial"], "cache_path": f"{p['serial']}/prints/{name}", "expected_size": local.stat().st_size}
        watch = asyncio.create_task(_watch_upload(name, on_progress))
        try:
            async with aiohttp.ClientSession(headers=_headers(), timeout=aiohttp.ClientTimeout(total=900)) as s:
                async with s.post(f"{_supervisor_url()}/core/api/{DOMAIN}/ensure_cache_file", json=body) as r:
                    text = await r.text()
            if r.status == 200 and json.loads(text).get("status") in ("uploaded", "present"):
                return "ha-bambulab"
            reason = f"HTTP {r.status} {text[:200]}"
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            reason = str(err) or type(err).__name__
        finally:
            watch.cancel()
        cache_file.unlink(missing_ok=True)
        log.warning("upload via ha-bambulab failed (%s), trying FTPS", reason)
    await asyncio.to_thread(ftps_upload, p, local, name, on_progress)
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
        async with s.post(f"{_supervisor_url()}/core/api/services/{DOMAIN}/print_project_file", json=data) as r:
            if r.status != 200:
                raise PrinterError(f"print_project_file: HTTP {r.status} {(await r.text())[:300]}")


async def notify(name: str, data: dict) -> None:
    async with aiohttp.ClientSession(headers=_headers(), timeout=aiohttp.ClientTimeout(total=20)) as s:
        async with s.post(f"{_supervisor_url()}/core/api/services/notify/{name}", json=data) as r:
            if r.status != 200:
                raise PrinterError(f"notify.{name}: HTTP {r.status} {(await r.text())[:200]}")


async def phones() -> list[dict]:
    """Notify actions of the companion apps with the name of the device."""
    async with aiohttp.ClientSession(headers=_headers(), timeout=aiohttp.ClientTimeout(total=20)) as s:
        async with s.get(f"{_supervisor_url()}/core/api/services") as r:
            if r.status != 200:
                raise PrinterError(f"Home Assistant is not reachable: HTTP {r.status}")
            services = next((d["services"] for d in await r.json() if d["domain"] == "notify"), {})
    titles = {"mobile_app_" + re.sub(r"[^a-z0-9]+", "_", e.get("title", "").lower()).strip("_"): e["title"]
              for e in _config_entries() if e["domain"] == "mobile_app" and e.get("title")}
    names = [n for n in services if n.startswith("mobile_app_")]
    return [{"action": n, "name": titles.get(n) or n.removeprefix("mobile_app_").replace("_", " ")} for n in sorted(names)]


async def mqtt_credentials() -> dict:
    async with aiohttp.ClientSession(headers=_headers()) as s, s.get(f"{_supervisor_url()}/services/mqtt") as r:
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
                if callback:
                    callback(buf)
            # close_notify is required by strict servers, but the printer may never answer it: bounded wait.
            conn.settimeout(5)
            try:
                conn.unwrap()
            except (OSError, ssl.SSLError):
                pass
        return self.voidresp()

    def read(self, path: str) -> Iterator[bytes]:
        """As retrbinary, but without waiting for the TLS close of the printer."""
        self.voidcmd("TYPE I")
        with self.transfercmd(f"RETR {path}") as conn:
            while data := conn.recv(65536):
                yield data
        self.voidresp()

    def retrieve(self, path: str, file) -> None:
        for data in self.read(path):
            file.write(data)
            files.check_size(file.tell())

    def list(self, folder: str) -> list[str]:
        """As retrlines, but without waiting for the TLS close of the printer."""
        self.sendcmd("TYPE A")
        with self.transfercmd(f"LIST {folder}") as conn, conn.makefile("r", encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
        self.voidresp()
        return lines


@contextlib.contextmanager
def _ftps(p: dict):
    """Logged-in FTPS connection to the printer."""
    if not p["host"] or not p["access_code"]:
        raise PrinterError("no printer host/access code in ha-bambulab for FTPS")
    ctx = ssl.create_default_context()
    # The printer signs its certificate itself: _verify_tls_connection compares it before the access code is sent.
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    ftp = _ImplicitFTPS(ctx)
    try:
        ftp.connect(p["host"], FTPS_PORT, timeout=30)
        _verify_tls_connection(ftp, p["serial"])
        ftp.login("bblp", p["access_code"])
        ftp.prot_p()
        yield ftp
    finally:
        try:
            ftp.quit()
        except (ftplib.Error, OSError, EOFError, AttributeError):  # AttributeError: never connected
            ftp.close()


def ftps_upload(p: dict, local: Path, name: str, on_progress: Callable[[int], None]) -> None:
    with _ftps(p) as ftp, local.open("rb") as f:
        size = local.stat().st_size
        ftp.storbinary(f"STOR /{name}", f, callback=lambda _: on_progress(f.tell() * 100 // size))


# --- stored files ------------------------------------------------------------------------------------------------

FILE_TYPES = (".3mf", ".gcode", ".avi", ".mp4")
PRINTER_FOLDERS = ("/", "/cache", "/timelapse")


def cached_files(serial: str) -> list[dict]:
    """Prints and timelapses in the media cache of ha-bambulab, newest first; image is the path of the picture."""
    root = CACHE_ROOT / printer(serial)["serial"]
    result = []
    for path in root.rglob("*"):
        if path.suffix.lower() not in FILE_TYPES or path.name.endswith(".gcode.gcode"):  # G-code unpacked by ha-bambulab
            continue
        picture = next((i for i in (path.with_suffix(".png"), path.with_suffix(".jpg")) if i.exists()), None)
        stat = path.stat()
        result.append(_file(str(path.relative_to(root)), stat.st_size, stat.st_mtime, str(picture.relative_to(root)) if picture else None))
    return sorted(result, key=lambda f: -f["modified"])


def _file(path: str, size: int, modified: float, image: str | None) -> dict:
    # ha-bambulab puts the size in front of the name.
    return {"path": path, "name": Path(path).name.removeprefix(f"{size}-"), "size": size, "modified": modified, "image": image}


def cached_image(serial: str, image: str) -> Path | None:
    root = (CACHE_ROOT / printer(serial)["serial"]).resolve()
    path = (root / image).resolve()
    return path if path.is_relative_to(root) and path.suffix in (".png", ".jpg") and path.is_file() else None


def printer_files(serial: str) -> list[dict]:
    """Files on the SD card of the printer, newest first."""
    images = {(f["name"], f["size"]): f["image"] for f in cached_files(serial)}
    found, now = [], datetime.now(UTC)
    try:
        with _ftps(printer(serial)) as ftp:
            for folder in PRINTER_FOLDERS:
                with contextlib.suppress(ftplib.error_perm):  # no such folder
                    for name, size, modified in filter(None, (_list_line(line, now) for line in ftp.list(folder))):
                        found.append(_file(f"{folder.rstrip('/')}/{name}", size, modified, None))
    except (ftplib.Error, OSError, EOFError) as err:
        raise PrinterError(f"printer storage not readable: {err or type(err).__name__}") from err
    # The printer unpacks the G-code of a 3MF as <name>_plate_<n>.gcode: shown only if the 3MF is gone.
    projects = {re.sub(r"(\.gcode)?\.3mf$", "", Path(f["path"]).name, flags=re.I) for f in found if f["path"].lower().endswith(".3mf")}
    found = [f for f in found if not (m := re.fullmatch(r"(.+)_plate_\d+\.gcode", Path(f["path"]).name)) or m[1] not in projects]
    return sorted((dict(f, image=images.get((f["name"], f["size"]))) for f in found if Path(f["name"]).suffix.lower() in FILE_TYPES),
                  key=lambda f: -f["modified"])


def fetch_file(serial: str, source: str, path: str, size: int, target: Path) -> None:
    """Copy a stored 3MF to target; a file of the printer comes from the media cache if it is there too."""
    if Path(path).suffix.lower() != ".3mf":
        raise PrinterError("only 3MF files can be printed")
    local = local_copy(serial, source, path, size)
    if local is None:
        files.check_size(size)
        files.check_space(target.parent, size)
        try:
            with _ftps(printer(serial)) as ftp, target.open("wb") as f:
                ftp.retrieve(path, f)
        except (ftplib.Error, OSError, EOFError) as err:
            raise PrinterError(f"printer storage not readable: {err or type(err).__name__}") from err
        return
    files.check_size(local.stat().st_size)
    files.check_space(target.parent, local.stat().st_size)
    shutil.copyfile(local, target)


def local_copy(serial: str, source: str, path: str, size: int) -> Path | None:
    """A stored file in the media cache; None if it is only on the printer."""
    root = (CACHE_ROOT / printer(serial)["serial"]).resolve()
    if source == "printer":
        name = _file(path, size, 0, None)["name"]
        path = next((f["path"] for f in cached_files(serial) if (f["name"], f["size"]) == (name, size)), None)
        if path is None:
            return None
    local = (root / path).resolve()
    if not local.is_relative_to(root) or not local.is_file() or local.suffix.lower() not in FILE_TYPES:
        raise PrinterError("file not found")
    return local


def read_file(serial: str, path: str) -> Iterator[bytes]:
    """Content of a listed file on the SD card, piece by piece: videos are not stored in between."""
    folder, _, name = path.rpartition("/")
    if (folder or "/") not in PRINTER_FOLDERS or Path(name).suffix.lower() not in FILE_TYPES:
        raise PrinterError("file not found")
    try:
        with _ftps(printer(serial)) as ftp:
            yield from ftp.read(path)
    except (ftplib.Error, OSError, EOFError) as err:
        raise PrinterError(f"printer storage not readable: {err or type(err).__name__}") from err


def _list_line(line: str, now: datetime) -> tuple[str, int, float] | None:
    """(name, size, time) of a line of LIST; None for folders and unknown lines."""
    m = re.match(r"-\S*\s+\d+\s+\S+\s+\S+\s+(\d+)\s+(\w{3}\s+\d+)\s+(\d{4}|\d+:\d+)\s(.+)$", line)
    if not m:
        return None
    # Recent files have a time instead of the year. The clock of the printer can be ahead.
    for year in (m[3],) if ":" not in m[3] else (now.year + 1, now.year, now.year - 1):
        with contextlib.suppress(ValueError):
            time_of_day = m[3] if ":" in m[3] else "0:00"
            date = datetime.strptime(f"{year} {m[2]} {time_of_day}", "%Y %b %d %H:%M").replace(tzinfo=UTC)
            if date <= now + timedelta(days=31):
                return m[4], int(m[1]), date.timestamp()
    return None
