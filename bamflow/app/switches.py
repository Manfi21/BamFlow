"""Power plug of a printer and additional lights: any Home Assistant entities chosen in the settings tab."""

import asyncio
import logging
import re
from collections.abc import Callable

import aiohttp

from . import ha
from .pipeline import ACTIVE

POWER_DOMAINS = ("switch", "input_boolean")
LIGHT_DOMAINS = ("light", "switch", "input_boolean")
HOT_C = 50  # below, the hotend needs no fan any more
AUTO_OFF_C = 100
AUTO_OFF_POLL_S = 10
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
    def __init__(self, saved: dict, auto: dict[str, bool], save_auto: Callable[[dict], None]):
        self.plugs: dict[str, str] = saved.get("plugs", {})  # serial -> entity
        self.lights: list[str] = saved.get("lights", [])
        self.auto = auto  # switch off after the print, once: serial -> a print was seen
        self.save_auto = save_auto
        self.auto_errors: dict[str, str] = {}  # logged once

    def change(self, plugs: dict, lights: list) -> dict:
        """Checked new choice, to be saved by the caller."""
        plugs = {ha.printer(serial)["serial"]: _checked(e, POWER_DOMAINS) for serial, e in plugs.items() if e}
        self.lights = list(dict.fromkeys(_checked(e, LIGHT_DOMAINS) for e in lights))
        for serial in [s for s in self.auto if plugs.get(s) != self.plugs.get(s)]:
            self._set_auto(serial, None)
        self.plugs = plugs
        return self.saved()

    def saved(self) -> dict:
        return {"plugs": self.plugs, "lights": self.lights}

    async def status(self, serial: str) -> dict:
        """Configured entities for the printer card; on is None if Home Assistant has no state."""
        plug = self.plugs.get(serial)
        entities = [plug, *self.lights] if plug else self.lights
        if not entities:
            return {"power": None, "lights": [], "auto_off": False}
        async with aiohttp.ClientSession(headers=ha._headers(), timeout=aiohttp.ClientTimeout(total=20)) as s:
            states = await asyncio.gather(*(self._state(s, e) for e in entities))
        return {"power": states[0] if plug else None, "lights": states[1:] if plug else states, "auto_off": serial in self.auto}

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
        if not on:
            self._set_auto(serial, None)
        log.info("%s switched %s", plug, "on" if on else "off")

    # --- switch off after the print ---

    def _set_auto(self, serial: str, seen: bool | None) -> None:
        if self.auto.get(serial) is not seen:
            if seen is None:
                del self.auto[serial]
            else:
                self.auto[serial] = seen
            self.save_auto(self.auto)

    @staticmethod
    async def _values(serial: str) -> tuple[str, float | None, float]:
        """Print status, nozzle temperature and its target."""
        sensors = await ha._sensors(serial, ("print_status", "nozzle_temp", "target_nozzle_temp"))

        def number(key: str) -> float | None:
            try:
                return float(sensors[key]["state"])
            except (KeyError, ValueError):  # missing, unknown
                return None
        return sensors.get("print_status", {}).get("state", ""), number("nozzle_temp"), number("target_nozzle_temp") or 0

    async def set_auto_off(self, serial: str, on: bool) -> None:
        if not on:
            return self._set_auto(serial, None)
        if not self.plugs.get(serial):
            raise ha.PrinterError("no power switch configured for this printer")
        status, nozzle, _ = await self._values(serial)
        # Still hot: a print has just finished. Otherwise it waits for the next one.
        self._set_auto(serial, status in ACTIVE or (status in ha.FREE and (nozzle or 0) >= AUTO_OFF_C))

    async def check_auto_off(self, serial: str, busy: Callable[[], bool]) -> None:
        """busy: the pipeline has a print that is being sent, about to start or running."""
        status, nozzle, target = await self._values(serial)
        if serial not in self.auto:  # canceled while waiting for HA
            return
        if status in ACTIVE:
            return self._set_auto(serial, True)
        # Every doubt keeps the power on: unknown values, a new print on its way, somebody heating the nozzle.
        if not self.auto[serial] or status not in ha.FREE or busy() or nozzle is None or max(nozzle, target) >= AUTO_OFF_C:
            return
        log.info("print is over, nozzle at %.0f °C: switching the printer off", nozzle)
        await self.power(serial, False, False, True)

    async def run_auto_off(self, busy: Callable[[str], bool]) -> None:
        while True:
            for serial in list(self.auto):
                try:
                    await self.check_auto_off(serial, lambda s=serial: busy(s))
                    self.auto_errors.pop(serial, None)
                except Exception as err:  # HA restarting: try again
                    reason = str(err) or type(err).__name__
                    if self.auto_errors.get(serial) != reason:
                        log.warning("switching off after the print: %s", reason)
                    self.auto_errors[serial] = reason
            await asyncio.sleep(AUTO_OFF_POLL_S)

    async def light(self, entity: str, on: bool) -> None:
        if entity not in self.lights:
            raise ha.PrinterError("this light is not configured")
        await self._switch(entity, on)

    @staticmethod
    async def _switch(entity: str, on: bool) -> None:
        await ha._call_service(entity.split(".")[0], "turn_on" if on else "turn_off", {"entity_id": entity})
