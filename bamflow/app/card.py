"""Installs the dashboard card: file in /config/www and entry in the dashboard resources of Home Assistant."""

import asyncio
import hashlib
import logging
import socket
from pathlib import Path

from . import ha

SOURCE = Path(__file__).parent.parent / "bamflow-card.js"
WWW = Path("/homeassistant/www")
URL = f"/local/{SOURCE.name}"
ATTEMPTS, RETRY_S = 10, 30
log = logging.getLogger(__name__)


def _url() -> str:
    """The query makes browsers load a changed card and tells it the app slug (host name of the container)."""
    version = hashlib.sha256(SOURCE.read_bytes()).hexdigest()[:8]
    return f"{URL}?app={socket.gethostname().replace('-', '_')}&v={version}"


async def _call(ws, number: int, **command) -> list | dict:
    await ws.send_json({"id": number, **command})
    answer = await ws.receive_json()
    if not answer.get("success"):
        raise ha.PrinterError(f"Home Assistant: {answer.get('error', {}).get('message', 'no answer')}")
    return answer["result"]


async def install() -> None:
    changed = not WWW.is_dir()
    if changed:
        log.warning("dashboard card: folder www is new, restart Home Assistant once")
        WWW.mkdir()
    target = WWW / SOURCE.name
    if not target.exists() or target.read_bytes() != SOURCE.read_bytes():
        tmp = WWW / f"{SOURCE.name}.tmp"
        tmp.write_bytes(SOURCE.read_bytes())
        tmp.replace(target)
        changed = True
    async with ha.websocket() as ws:
        resources = await _call(ws, 1, type="lovelace/resources/list")
        entry = next((r for r in resources if r["url"].split("?")[0] == URL), None)
        if not entry:
            await _call(ws, 2, type="lovelace/resources/create", res_type="module", url=_url())
        elif entry["url"] != _url():
            await _call(ws, 2, type="lovelace/resources/update", resource_id=entry["id"], url=_url())
        elif not changed:
            return
    log.info("dashboard card installed (%s), reload the dashboard in the browser", _url())


async def run() -> None:
    """Install at the start; Home Assistant may still be starting."""
    for attempt in range(ATTEMPTS):
        try:
            return await install()
        except Exception as err:  # the app works without the card
            error = err
        await asyncio.sleep(RETRY_S)
    log.error("dashboard card not installed: %s. Add %s as JavaScript module in the dashboard resources", error, URL)
