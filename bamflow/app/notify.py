"""Phone notifications: events of ha-bambulab and the pipeline, release of the next print from the phone."""

import asyncio
import logging
import re

import aiohttp

from . import ha
from .pipeline import STOPPED, Pipeline

ACTION = "BAMFLOW_RELEASE"
TAP_EVENT = "mobile_app_notification_action"
RETRY_S = 10
# The first of these after the last layer: the end code cools the nozzle or the bed before it lowers the bed. Which one comes
# first depends on the end code. No filament is printed below 180 °C.
COOLING = {"target_nozzle_temp": 180, "target_bed_temp": 1}
PHOTO_DELAY_S = 5  # the print head moves aside, the camera picture is a little late
log = logging.getLogger(__name__)

# event type of ha-bambulab: (kind = option notify_<kind>, text)
EVENTS = {
    "event_print_finished": ("finished", "finished"),
    "event_print_failed": ("error", "failed"),
    "event_print_canceled": ("error", "canceled"),
    "event_print_error": ("error", "error"),
    "event_printer_error": ("error", "error"),
    "event_print_started": ("start", "started"),
}
TEXTS = {
    "en": {
        "finished": "Finished: {name}", "failed": "Print failed: {name}", "canceled": "Print canceled: {name}",
        "error": "Error {code}: {error}", "started": "Print started: {name}", "paused": "Print paused: {name}",
        "next": "Next: {name} ({time}, {weight} g). Is the plate empty?", "release": "Plate is empty, print next",
        "test": "Notifications of BamFlow arrive here.",
        "halted": "Pipeline stopped: {error}", "not_started": "Next print not started: {error}",
        "sliced": "Sliced: {name} ({time}, {weight} g)", "slice_failed": "Slicing failed: {name}: {error}",
    },
    "de": {
        "finished": "Fertig: {name}", "failed": "Druck fehlgeschlagen: {name}", "canceled": "Druck abgebrochen: {name}",
        "error": "Fehler {code}: {error}", "started": "Druck gestartet: {name}", "paused": "Druck pausiert: {name}",
        "next": "Als Nächstes: {name} ({time}, {weight} g). Ist die Platte leer?", "release": "Platte ist leer, nächsten drucken",
        "test": "Benachrichtigungen von BamFlow kommen hier an.",
        "halted": "Pipeline angehalten: {error}", "not_started": "Nächster Druck nicht gestartet: {error}",
        "sliced": "Geslicet: {name} ({time}, {weight} g)", "slice_failed": "Slicen fehlgeschlagen: {name}: {error}",
    },
}
# German reasons, as in web/i18n.js: only those that can reach a notification.
REASONS_DE = [
    (r"print start failed: (.*)", "Druckstart fehlgeschlagen: {}"),
    (r"printer did not start the print", "Der Drucker hat den Druck nicht gestartet"),
    (r"app restarted during the print start, check the printer", "App wurde während des Druckstarts neu gestartet, bitte Drucker prüfen"),
    (r"pipeline has changed, try again", "Die Pipeline hat sich geändert, bitte in BamFlow nachsehen"),
    (r"a print of the pipeline is still running", "Ein Druck der Pipeline läuft noch"),
    (r"pipeline is empty", "Die Pipeline ist leer"),
    (r"(.*) is not ready \(status: (.*)\)", "{} ist nicht bereit (Status: {})"),
    (r"(.*) blocks print starts: .*", "{} blockiert den Druckstart: LAN-Only und Developer Mode am Drucker einschalten"),
    (r"sliced for (.+), but (.+) holds (.+)", "Gesliced für {}, in {} ist aber {}. Zum Bestätigen BamFlow öffnen"),
    (r"One of the plate is empty or has no object fully inside it.*", "Das Modell passt nicht vollständig auf die Druckplatte oder ist zu hoch"),
    (r"slicer service (\S+) not reachable: .*", "Der Slicer-Dienst {} ist nicht erreichbar"),
    (r"the slicer service does not accept the slicer key", "Der Slicer-Dienst lehnt den Schlüssel ab"),
    (r"the slicer service has version (\S+), the app (\S+): update the app",
     "Der Slicer-Dienst hat Version {}, die App {}. Bitte die App aktualisieren"),
    (r"the slicer service has version (\S+), the app (\S+): update the slicer service",
     "Der Slicer-Dienst hat Version {}, die App {}. Bitte den Slicer-Dienst aktualisieren"),
    (r"no slicer on this computer: .*", "Dieser Rechner kann nicht slicen, bitte einen Slicer-Dienst eintragen"),
    (r"Layer height cannot exceed nozzle diameter", "Die Schichthöhe ist größer als der Düsendurchmesser"),
    (r"Plate \d+: (.+) does not support filament (.+)", "Die Druckplatte {} ist für Filament {} nicht geeignet"),
    (r"The input model file to the slicer can not be parsed\.", "Die Modelldatei ist leer oder beschädigt"),
    (r"every used filament needs a tray", "Jedes verwendete Filament braucht ein Fach"),
    (r"mixing external spool and AMS is not supported", "Externe Spule und AMS lassen sich nicht mischen"),
]


def reason_de(reason: str) -> str:
    """Unknown reasons stay in English."""
    if reason.startswith("sliced for ") and "; " in reason:  # one part per tray
        return "; ".join(reason_de(part) for part in reason.split("; "))
    for pattern, text in REASONS_DE:
        if match := re.fullmatch(pattern, reason, re.S):
            return text.format(*(reason_de(g) for g in match.groups()))
    return reason


def parse_phones(text: str) -> list[str]:
    """Names of notify actions, with or without "notify.", separated by commas."""
    names = [n.strip().removeprefix("notify.") for n in text.split(",") if n.strip()]
    for name in names:
        if not re.fullmatch(r"[a-z0-9_]+", name):
            log.warning("notifications: %r is not the name of a notify action", name)
    return [n for n in names if re.fullmatch(r"[a-z0-9_]+", n)]


def _amounts(item: dict) -> dict:
    minutes = round(item["prediction_s"] / 60)
    return {"time": f"{minutes // 60} h {minutes % 60} min", "weight": round(item["weight_g"])}


KINDS = {"finished": True, "error": True, "pause": True, "start": False}  # with defaults


class Notifier:
    def __init__(self, options: dict, pipeline: Pipeline):
        self.phones = parse_phones(options.get("notify_phones") or "")
        self.kinds = {k for k, default in KINDS.items() if options.get(f"notify_{k}", default)}
        self.has_phones = asyncio.Event()
        self.language = options.get("language", "system")
        self.pipeline = pipeline
        self.halts = {serial: q["error"] for serial, q in pipeline.queues.items()}  # known before the start
        self.photos: dict[str, str] = {}  # serial -> picture of the print, taken before the bed goes down
        self.tasks: set[asyncio.Task] = set()

    def change(self, settings: dict) -> dict:
        """Choice of the settings tab, to be saved by the caller."""
        phones = [str(p) for p in settings.get("phones") or []]
        if wrong := [p for p in phones if not re.fullmatch(r"[a-z0-9_]+", p)]:
            raise ValueError(f"not a notify action: {wrong[0]}")
        self.phones = list(dict.fromkeys(phones))
        self.kinds = {k for k, default in KINDS.items() if settings.get(k, default) is True}
        if self.phones:
            self.has_phones.set()
        return self.saved()

    def saved(self) -> dict:
        return {"phones": self.phones, **{k: k in self.kinds for k in KINDS}}

    async def test(self) -> None:
        for phone in self.phones:
            await ha.notify(phone, {"title": "BamFlow", "message": self.text("test"), "data": {"tag": "bamflow-test"}})

    def text(self, key: str, **values) -> str:
        language = ha.language() if self.language == "system" else self.language
        german = language.startswith("de")
        if german and "error" in values:
            values["error"] = reason_de(str(values["error"]))
        return TEXTS["de" if german else "en"][key].format(**values)

    def _background(self, coroutine) -> None:
        """A failed notification must not disturb jobs or the pipeline."""
        task = asyncio.create_task(coroutine)
        self.tasks.add(task)
        task.add_done_callback(self._done)

    def _done(self, task: asyncio.Task) -> None:
        self.tasks.discard(task)
        if not task.cancelled() and task.exception():
            log.warning("notification: %s", task.exception())

    async def _send(self, title: str, message: str, tag: str, actions: list[dict] | None = None, image: str | None = None) -> None:
        """A newer notification with the same tag replaces the older one on the phone."""
        page = f"/app/{ha.app_slug()}"
        data = {"tag": tag, "actions": actions or [], "clickAction": page, "url": page}  # Android, iOS
        if image:
            data["image"] = image
        for phone in self.phones:
            try:
                await ha.notify(phone, {"title": title, "message": message, "data": data})
            except (ha.PrinterError, aiohttp.ClientError, TimeoutError) as err:
                log.warning("notification to %s: %s", phone, err or type(err).__name__)

    # --- app ---------------------------------------------------------------------------------------------------

    def job(self, job: dict) -> None:
        """Slicing finished or failed."""
        if self.phones and "start" in self.kinds:
            self._background(self._job(dict(job)))

    async def _job(self, job: dict) -> None:
        text = (self.text("slice_failed", name=job["file"], error=job["message"]) if job["state"] == "error"
                else self.text("sliced", name=job["file"], **_amounts(job["report"])))
        await self._send("BamFlow", text, f"bamflow-job-{job['id']}")

    def pipeline_changed(self, serial: str) -> None:
        error = self.pipeline.state(serial)["error"]
        if error == self.halts.get(serial, ""):
            return
        self.halts[serial] = error
        # A failed or canceled print is reported through the event of ha-bambulab.
        if self.phones and "error" in self.kinds and error and not error.startswith(STOPPED):
            self._background(self._halted(serial, error))

    async def _halted(self, serial: str, error: str) -> None:
        await self._send(ha.printer(serial)["name"], self.text("halted", error=error), f"bamflow-{serial}")

    # --- Home Assistant ----------------------------------------------------------------------------------------

    async def run(self) -> None:
        while True:
            if not self.phones:
                self.has_phones.clear()
                await self.has_phones.wait()
            try:
                await self._listen()
                reason = "connection closed"
            except Exception as err:  # Home Assistant restarting
                reason = str(err) or type(err).__name__
            log.warning("notifications: %s, reconnecting in %s s", reason, RETRY_S)
            await asyncio.sleep(RETRY_S)

    async def _listen(self) -> None:
        # Own trigger: ha-bambulab has a pause event only from 3.0.2 on.
        printers = await ha.printers()
        status = {entity: p["serial"] for p in printers if (entity := await ha.status_entity(p["serial"]))}
        commands = [{"type": "subscribe_events", "event_type": f"{ha.DOMAIN}_event"},
                    {"type": "subscribe_events", "event_type": TAP_EVENT}]
        if status:
            commands.append({"type": "subscribe_trigger", "trigger": {
                "platform": "state", "entity_id": list(status), "to": "pause", "not_from": ["unavailable", "unknown"]}})
        heaters = {}
        for key, below in COOLING.items():
            if found := {entity: p["serial"] for p in printers if (entity := await ha.sensor_entity(p["serial"], key))}:
                heaters |= found
                commands.append({"type": "subscribe_trigger", "trigger": {
                    "platform": "numeric_state", "entity_id": list(found), "below": below}})
        async with ha.websocket() as ws:
            for number, command in enumerate(commands, 1):
                await ws.send_json({"id": number, **command})
            async for message in ws:
                answer = message.json()
                if answer.get("success") is False:
                    log.warning("notifications: %s", answer.get("error", {}).get("message"))
                event = answer.get("event", {})
                if trigger := event.get("variables", {}).get("trigger"):
                    if serial := heaters.get(trigger["entity_id"]):
                        self._background(self._photo(serial))
                    else:
                        self._background(self._printer(status[trigger["entity_id"]], "pause", "paused", {}))
                elif event.get("event_type") == TAP_EVENT:
                    self._background(self._tapped(event["data"].get("action") or ""))
                elif event.get("data", {}).get("type") in EVENTS:
                    data = event["data"]
                    serial = next((p["serial"] for p in printers if p["device_id"] == data["device_id"]), None)
                    if serial:
                        self._background(self._printer(serial, *EVENTS[data["type"]], data))

    async def _photo(self, serial: str) -> None:
        if not self.phones or "finished" not in self.kinds or serial in self.photos or not await ha.after_last_layer(serial):
            return
        await asyncio.sleep(PHOTO_DELAY_S)
        image = await ha.picture(serial, live=True)
        if image and image.startswith("/media/"):  # otherwise the camera gets a second chance at the end
            self.photos[serial] = image

    async def _printer(self, serial: str, kind: str, key: str, data: dict) -> None:
        photo = self.photos.pop(serial, None) if key not in ("paused", "error") else None  # only for the print it shows
        if not self.phones or kind not in self.kinds:
            return
        title, tag = ha.printer(serial)["name"], f"bamflow-{serial}"
        if key == "error":
            code = data.get("code", "")
            return await self._send(title, self.text(key, code=code, error=data.get("error", "")), f"{tag}-{code}")
        current = self.pipeline.state(serial)["current"]
        name = current["name"] if current else (await ha.live_status(serial))["subtask_name"] or "?"
        text, actions = self.text(key, name=name), []
        image = None
        if key != "started":  # ha-bambulab still has the picture of the last print then
            try:
                image = key == "finished" and photo or await ha.picture(serial, live=key == "finished")
            except (OSError, aiohttp.ClientError, ValueError) as err:  # TimeoutError is an OSError
                log.warning("notification without picture: %s", err or type(err).__name__)
        if key == "finished":
            for _ in range(20):  # the pipeline sees the end of its print a few seconds later
                if not self.pipeline.state(serial)["current"]:
                    break
                await asyncio.sleep(1)
            state = self.pipeline.state(serial)
            if state["items"] and not state["current"]:
                item = state["items"][0]
                text += "\n" + self.text("next", name=item["name"], **_amounts(item))
                actions = [{"action": f"{ACTION}|{serial}|{item['id']}", "title": self.text("release")}]
        await self._send(title, text, tag, actions, image)

    async def _tapped(self, action: str) -> None:
        prefix, _, rest = action.partition("|")
        serial, _, item_id = rest.partition("|")
        if prefix != ACTION:
            return
        printer = ha.printer(serial)
        try:
            items = self.pipeline.state(serial)["items"]
            if not items or items[0]["id"] != item_id:  # an old notification says nothing about the plate now
                raise ha.PrinterError("pipeline has changed, try again")
            await self.pipeline.release(serial)
        except Exception as err:
            log.warning("%s: not started from the phone: %s", printer["name"], err)
            await self._send(printer["name"], self.text("not_started", error=err), f"bamflow-{serial}")
