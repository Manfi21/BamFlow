"""HA Supervisor API wrappers — replaces direct .storage file reads."""

import asyncio
import logging
import os
from collections.abc import Callable
from functools import wraps
from pathlib import Path

import aiohttp

log = logging.getLogger(__name__)


def _supervisor_url() -> str:
    """Get Supervisor URL from environment (read each time for test compatibility)."""
    return os.environ.get("HA_SUPERVISOR", "http://supervisor")

# Cache for registry data (TTL seconds)
_REGISTRY_TTL = 60
_registry_cache: dict[str, tuple[float, list[dict]]] = {}


def _headers() -> dict:
    return {"Authorization": f"Bearer {os.environ.get('SUPERVISOR_TOKEN', '')}"}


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


async def _get_json(session: aiohttp.ClientSession, url: str) -> list[dict] | dict | None:
    try:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=20)) as r:
            if r.status == 200:
                return await r.json()
            log.warning("HA API %s: HTTP %s", url, r.status)
    except (aiohttp.ClientError, asyncio.TimeoutError) as err:
        log.warning("HA API %s: %s", url, err)
    return None


@_cached()
async def get_config_entries(domain: str | None = None) -> list[dict]:
    """All config entries, optionally filtered by domain."""
    data = await _get_json(await _session(), f"{_supervisor_url()}/core/api/config/config_entries/entry")
    if not data:
        return []
    entries = data.get("data", {}).get("entries", [])
    if domain:
        entries = [e for e in entries if e.get("domain") == domain]
    return entries


@_cached()
async def get_devices() -> list[dict]:
    """All devices from device registry."""
    data = await _get_json(await _session(), f"{_supervisor_url()}/core/api/config/device_registry/list")
    if not data:
        return []
    return data.get("data", {}).get("devices", [])


@_cached()
async def get_entities() -> list[dict]:
    """All entities from entity registry."""
    data = await _get_json(await _session(), f"{_supervisor_url()}/core/api/config/entity_registry/list")
    if not data:
        return []
    return data.get("data", {}).get("entities", [])


async def get_entity_state(entity_id: str) -> dict | None:
    """Single entity state (no caching, real-time)."""
    data = await _get_json(await _session(), f"{_supervisor_url()}/core/api/states/{entity_id}")
    return data


async def _session() -> aiohttp.ClientSession:
    """Create a new session with auth headers."""
    return aiohttp.ClientSession(headers=_headers())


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