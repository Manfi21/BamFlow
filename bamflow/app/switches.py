"""Power plug of a printer and additional lights: any Home Assistant entities chosen in the settings tab."""

import asyncio
import logging
import re

import aiohttp

from . import ha
from .pipeline import ACTIVE

POWER_DOMAINS = ("switch", "input_boolean")
LIGHT_DOMAINS = ("light", "switch", "input_boolean")
HOT_C = 50  # below, the hotend needs no fan any more
log = logging.getLogger(__name__)


async def available() -> list[dict]:
    """Entities to choose from; those of ha-bambulab are already on the card."""
    known = {e["entity_id"]: e for e in await ha.get_entities()}
    result = [{"entity": e["entity_id"], "name": e.get("attributes", {}).get("friendly_name") or e["entity_id"]} for e in await ha.get_states()
              if e["entity_id"].split(".")[0] in LIGHT_DOMAINS and known.get(e["entity_id"], {}).get("platform") != ha.DOMAIN]
    return sorted(result, key=lambda e: e["name"].casefold())


def _checked(entity, domains: tuple) -> str:
    if not re.fullmatch(rf"({'|'.join(domains)})\.[a-z0-9_]+", str(entity)):
        raise ValueError(f"entity not usable here: {entity}")
    return entity


class Switches:
    def __init__(self, saved: dict):
        self.plugs: dict[str, str] = saved.get("plugs", {})  # serial -> entity
        self.lights: list[str] = saved.get("lights", [])

    def change(self, plugs: dict, lights: list) -> dict:
        """Checked new choice, to be saved by the caller."""
        plugs = {ha.printer(serial)["serial"]: _checked(e, POWER_DOMAINS) for serial, e in plugs.items() if e}
        self.lights = list(dict.fromkeys(_checked(e, LIGHT_DOMAINS) for e in lights))
        self.plugs = plugs
        return self.saved()

    def saved(self) -> dict:
        return {"plugs": self.plugs, "lights": self.lights}

    async def status(self, serial: str) -> dict:
        """Configured entities for the printer card; on is None if Home Assistant has no state."""
        plug = self.plugs.get(serial)
        entities = [plug, *self.lights] if plug else self.lights
        if not entities:
            return {"power": None, "lights": []}
        async with aiohttp.ClientSession(headers=ha._headers(), timeout=aiohttp.ClientTimeout(total=20)) as s:
            states = await asyncio.gather(*(self._state(s, e) for e in entities))
        return {"power": states[0] if plug else None, "lights": states[1:] if plug else states}

    @staticmethod
    async def _state(s: aiohttp.ClientSession, entity: str) -> dict:
        async with s.get(f"{ha._supervisor_url()}/core/api/states/{entity}") as r:
            data = await r.json() if r.status == 200 else {}
        return {"entity": entity, "name": data.get("attributes", {}).get("friendly_name") or entity,
                "on": {"on": True, "off": False}.get(data.get("state"))}

    async def power(self, serial: str, on: bool, sending: bool, confirmed: bool) -> None:
        plug = self.plugs.get(serial)
        if not plug:
            raise ha.PrinterError("no power switch configured for this printer")
        if not on and not confirmed:
            state = await ha.print_status(serial)
            if sending or state in ACTIVE:
                raise ha.ConfirmError("the printer is working: switching it off ends the print for good")
            nozzle = (await ha._sensors(serial, ("nozzle_temp",))).get("nozzle_temp", {}).get("state")
            try:
                hot = state != "offline" and float(nozzle) >= HOT_C  # offline: old values
            except (TypeError, ValueError):  # no value
                hot = False
            if hot:
                raise ha.ConfirmError(f"the nozzle is still {float(nozzle):.0f} °C hot, its fan should run until it has cooled down")
        await self._switch(plug, on)
        log.info("%s switched %s", plug, "on" if on else "off")

    async def light(self, entity: str, on: bool) -> None:
        if entity not in self.lights:
            raise ha.PrinterError("this light is not configured")
        await self._switch(entity, on)

    @staticmethod
    async def _switch(entity: str, on: bool) -> None:
        await ha._call_service(entity.split(".")[0], "turn_on" if on else "turn_off", {"entity_id": entity})
