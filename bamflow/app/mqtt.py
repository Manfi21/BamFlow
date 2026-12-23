"""Home Assistant entities through MQTT Discovery: job state, slice report, default preset selects, reprint button."""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable

import aiomqtt

log = logging.getLogger(__name__)
BASE = "bamflow"
DISCOVERY = "homeassistant"
SELECTS = {"printer": "Printer", "machine": "Machine preset", "process": "Process preset", "filament": "Filament preset"}


class Entities:
    def __init__(self, version: str, on_select: Callable[[str, str], Awaitable[None]],
                 on_print_last: Callable[[], Awaitable[None]], on_release: Callable[[str], Awaitable[None]]):
        self.version = version
        self.on_select = on_select
        self.on_print_last = on_print_last
        self.on_release = on_release
        self.client: aiomqtt.Client | None = None
        self.retained: dict[str, str] = {}  # last payload per topic, re-sent after reconnect

    async def run(self, credentials: dict) -> None:
        will = aiomqtt.Will(f"{BASE}/status", "offline", retain=True)
        while True:
            try:
                async with aiomqtt.Client(credentials["host"], int(credentials["port"]), username=credentials.get("username"),
                                          password=credentials.get("password"), will=will) as client:
                    self.client = client
                    await client.subscribe(f"{BASE}/+/+/set")
                    await client.subscribe(f"{BASE}/button/+/press")
                    await client.subscribe(f"{DISCOVERY}/status")
                    await self._announce()
                    log.info("MQTT connected")
                    async for message in client.messages:
                        try:
                            await self._handle(str(message.topic), message.payload.decode())
                        except aiomqtt.MqttError:
                            raise
                        except Exception as err:  # a rejected command must not end the connection
                            log.warning("MQTT command %s: %s", message.topic, err)
            except aiomqtt.MqttError as err:
                log.warning("MQTT: %s, reconnecting in 10 s", err)
                self.client = None
                await asyncio.sleep(10)

    async def _announce(self) -> None:
        await self.client.publish(f"{BASE}/status", "online", retain=True)
        for topic, payload in self.retained.items():
            await self.client.publish(topic, payload, retain=True)

    async def _handle(self, topic: str, payload: str) -> None:
        if topic == f"{DISCOVERY}/status" and payload == "online":
            await self._announce()  # HA restarted
        elif topic.startswith(f"{BASE}/select/") and topic.endswith("/set"):
            await self.on_select(topic.split("/")[2], payload)
        elif topic == f"{BASE}/button/print_last/press":
            await self.on_print_last()
        elif topic.startswith(f"{BASE}/button/release_"):
            await self.on_release(topic.split("/")[2].removeprefix("release_"))

    async def _publish(self, topic: str, payload) -> None:
        text = payload if isinstance(payload, str) else json.dumps(payload)
        self.retained[topic] = text
        if self.client:
            try:
                await self.client.publish(topic, text, retain=True)
            except aiomqtt.MqttError as err:
                log.warning("MQTT publish failed: %s", err)

    def _config(self, key: str, name: str, **extra) -> dict:
        return {
            "name": name,
            "unique_id": f"{BASE}_{key}",
            "availability_topic": f"{BASE}/status",
            "device": {"identifiers": [BASE], "name": "BamFlow", "model": "BambuStudio CLI",
                       "sw_version": self.version},
            **extra,
        }

    async def setup(self) -> None:
        sensors = {
            "job_state": ("Job state", f"{BASE}/job", "{{ value_json.state }}",
                          {"json_attributes_topic": f"{BASE}/job", "icon": "mdi:printer-3d"}),
            "job_progress": ("Job progress", f"{BASE}/job", "{{ value_json.progress }}", {"unit_of_measurement": "%"}),
            "last_print_time": ("Last print time", f"{BASE}/report", "{{ value_json.prediction_s }}",
                                {"device_class": "duration", "unit_of_measurement": "s"}),
            "last_filament": ("Last filament", f"{BASE}/report", "{{ value_json.weight_g }}",
                              {"unit_of_measurement": "g", "icon": "mdi:weight-gram"}),
            "last_file": ("Last file", f"{BASE}/report", "{{ value_json.file }}", {"icon": "mdi:file"}),
        }
        for key, (name, topic, template, extra) in sensors.items():
            await self._publish(f"{DISCOVERY}/sensor/{BASE}/{key}/config",
                                self._config(key, name, state_topic=topic, value_template=template, **extra))
        await self._publish(f"{DISCOVERY}/button/{BASE}/print_last/config",
                            self._config("print_last", "Print last job", command_topic=f"{BASE}/button/print_last/press",
                                         icon="mdi:printer-3d-nozzle"))

    async def publish_selects(self, options: dict[str, list[str]], values: dict[str, str]) -> None:
        for key, name in SELECTS.items():
            opts = options.get(key) or ["-"]
            await self._publish(f"{DISCOVERY}/select/{BASE}/{key}/config",
                                self._config(f"select_{key}", name, options=opts, icon="mdi:tune",
                                             command_topic=f"{BASE}/select/{key}/set",
                                             state_topic=f"{BASE}/select/{key}"))
            value = values.get(key)
            await self._publish(f"{BASE}/select/{key}", value if value in opts else opts[0])

    async def setup_pipeline(self, serial: str, printer: str) -> None:
        topic = f"{BASE}/pipeline/{serial}"
        await self._publish(f"{DISCOVERY}/sensor/{BASE}/pipeline_{serial}/config",
                            self._config(f"pipeline_{serial}", f"{printer} pipeline", state_topic=topic,
                                         value_template="{{ value_json.state }}", json_attributes_topic=topic,
                                         icon="mdi:tray-full"))
        await self._publish(f"{DISCOVERY}/button/{BASE}/release_{serial}/config",
                            self._config(f"release_{serial}", f"{printer} plate empty, print next",
                                         command_topic=f"{BASE}/button/release_{serial}/press", icon="mdi:check-bold"))

    async def publish_pipeline(self, serial: str, state: dict, warning: str) -> None:
        following = state["items"][0] if state["items"] else {}
        name = lambda i: f"{i['name']} (plate {i['plate']})"
        await self._publish(f"{BASE}/pipeline/{serial}", {
            "state": state["state"], "waiting": len(state["items"]), "error": state["error"],
            "current": name(state["current"]) if state["current"] else "",
            "next": name(following) if following else "",
            "next_print_time_s": following.get("prediction_s"), "next_weight_g": following.get("weight_g"),
            "material_warning": warning, "last_finished": state["last_finished"],
        })

    async def publish_job(self, job: dict) -> None:
        await self._publish(f"{BASE}/job", {k: job.get(k) for k in ("id", "state", "progress", "message", "file")})

    async def publish_report(self, report: dict) -> None:
        await self._publish(f"{BASE}/report", report)
