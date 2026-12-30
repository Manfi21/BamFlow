"""HA Supervisor WebSocket API wrappers for device and entity registries."""

import asyncio
import logging
import os
from collections.abc import Callable
from functools import wraps

import aiohttp

log = logging.getLogger(__name__)


def _supervisor_url() -> str:
    """Get Supervisor URL from environment (read each time for test compatibility)."""
    return os.environ.get("HA_SUPERVISOR", "http://supervisor")

# Cache for registry data (TTL seconds)
_REGISTRY_TTL = 60
_registry_cache: dict[str, tuple[float, list[dict]]] = {}


def _cached(ttl: int = _REGISTRY_TTL):
    """Simple TTL cache decorator for async functions returning list[dict]."""
    def decorator(func: Callable) -> Callable:
        @wraps(func)
        async def wrapper(*args, **kwargs):
            key = f"{func.__name__}:{args}:{kwargs}"
            now = asyncio.get_event_loop().time()
            if key in _registry_cache:
                ts, data = _registry_cache[key]
                if now - ts < ttl:
                    return data
            data = await func(*args, **kwargs)
            _registry_cache[key] = (now, data)
            return data
        return wrapper
    return decorator


async def _ws_command(command: str, **fields) -> list[dict]:
    """Run a Home Assistant WebSocket command and return its result."""
    try:
        async with aiohttp.ClientSession() as s, s.ws_connect(
            f"{_supervisor_url()}/core/websocket", heartbeat=30,
            timeout=aiohttp.ClientTimeout(total=20),
        ) as ws:
            await ws.receive_json()
            await ws.send_json({"type": "auth", "access_token": os.environ.get("SUPERVISOR_TOKEN", "")})
            await ws.receive_json()
            await ws.send_json({"id": 1, "type": command, **fields})
            async for message in ws:
                data = message.json()
                if data.get("id") == 1 and data.get("type") == "result":
                    if not data.get("success"):
                        log.warning("HA WS %s: %s", command, data.get("error"))
                        return []
                    return data.get("result") or []
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as err:
        log.warning("HA WS %s: %s", command, err)
    return []


@_cached()
async def get_devices() -> list[dict]:
    """All devices from device registry."""
    return await _ws_command("config/device_registry/list")


@_cached()
async def get_entities() -> list[dict]:
    """All entities from entity registry."""
    return await _ws_command("config/entity_registry/list")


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


# Import DOMAIN from ha.py to avoid circular import
try:
    from .ha import DOMAIN
except ImportError:
    DOMAIN = "bambu_lab"


def clear_cache() -> None:
    """Clear registry cache (e.g. after HA restart)."""
    _registry_cache.clear()
