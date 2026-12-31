"""HA Supervisor WebSocket API wrappers for device and entity registries."""

import asyncio
import contextlib
import logging
import os
import time

import aiohttp

DOMAIN = "bambu_lab"
log = logging.getLogger(__name__)


def _supervisor_url() -> str:
    """Get Supervisor URL from environment (read each time for test compatibility)."""
    return os.environ.get("HA_SUPERVISOR", "http://supervisor")


class PrinterError(Exception):
    pass


@contextlib.asynccontextmanager
async def websocket():
    """Authenticated WebSocket connection to Home Assistant."""
    # Without a size limit: the registries of a large installation have more than the 4 MB of aiohttp.
    async with aiohttp.ClientSession() as s, s.ws_connect(f"{_supervisor_url()}/core/websocket", heartbeat=30, max_msg_size=0) as ws:
        await ws.receive_json()
        await ws.send_json({"type": "auth", "access_token": os.environ.get("SUPERVISOR_TOKEN", "")})
        answer = await ws.receive_json()
        if answer.get("type") != "auth_ok":
            raise PrinterError(f"Home Assistant refused the login: {answer.get('message') or answer.get('type')}")
        yield ws


async def _ws_command(command: str) -> list[dict]:
    """Result of a Home Assistant WebSocket command; PrinterError if there is none."""
    try:
        async with asyncio.timeout(WS_TIMEOUT_S), websocket() as ws:
            await ws.send_json({"id": 1, "type": command})
            async for message in ws:
                data = message.json()
                if data.get("id") == 1 and data.get("type") == "result":
                    if not data.get("success"):
                        raise PrinterError(f"Home Assistant refused {command}: {data.get('error')}")
                    return data["result"]
        reason = "connection closed"
    except (aiohttp.ClientError, OSError, ValueError, TypeError) as err:  # TypeError: closed instead of an answer
        reason = str(err) or type(err).__name__
    raise PrinterError(f"Home Assistant is not reachable: {reason}")


WS_TIMEOUT_S = 15
_REGISTRY_TTL = 60
_RETRY_S = 5
_registry_cache: dict[str, tuple[float, list[dict]]] = {}  # command -> (valid until, result)


async def _registry(command: str) -> list[dict]:
    """Cached registry. While Home Assistant restarts the last known one is used, an error is never cached."""
    until, data = _registry_cache.get(command, (0.0, None))
    if data is not None and time.monotonic() < until:
        return data
    try:
        data, ttl = await _ws_command(command), _REGISTRY_TTL
    except PrinterError as err:
        if data is None:
            raise
        log.warning("%s, using the last known %s", err, command.split("/")[1])
        ttl = _RETRY_S
    _registry_cache[command] = (time.monotonic() + ttl, data)
    return data


async def get_devices() -> list[dict]:
    """All devices from device registry."""
    return await _registry("config/device_registry/list")


async def get_entities() -> list[dict]:
    """All entities from entity registry."""
    return await _registry("config/entity_registry/list")


async def get_states() -> list[dict]:
    """States of all entities. Not through REST: /api/states fails as a whole if one integration has an invalid state."""
    return await _ws_command("get_states")


def find_printer_devices(entries: list[dict], devices: list[dict]) -> list[dict]:
    """Match bambu_lab config entries to their devices. Pure logic, no I/O."""
    result = []
    for entry in entries:
        serial = entry.get("data", {}).get("serial")
        if not serial:
            continue
        device = next((d for d in devices if [DOMAIN, serial] in d.get("identifiers", [])), None)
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
