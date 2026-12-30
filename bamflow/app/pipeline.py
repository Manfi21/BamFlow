"""Print pipeline: one persistent queue per printer; every print is released by the user (empty plate)."""

import asyncio
import json
import logging
import shutil
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path

from . import ha

FREE = ("idle", "finish", "failed")
ACTIVE = ("prepare", "slicing", "running", "pause")
START_TIMEOUT_S = 900
POLL_S = 5
STOPPED = "print stopped"
log = logging.getLogger(__name__)


class Pipeline:
    def __init__(self, directory: Path, changed: Callable[[str], Awaitable[None]]):
        directory.mkdir(parents=True, exist_ok=True)
        self.dir = directory
        self.store = directory / "pipeline.json"
        self.changed = changed
        try:
            self.queues: dict[str, dict] = json.loads(self.store.read_text()) if self.store.exists() else {}
        except Exception as err:
            log.warning("pipeline.json unreadable, starting fresh: %s", err)
            self.queues = {}
        self.tasks: set[asyncio.Task] = set()
        for q in self.queues.values():
            if q["current"] and q["current"]["state"] == "uploading":
                self._halt(q, "app restarted during the print start, check the printer")

    def _queue(self, serial: str) -> dict:
        return self.queues.setdefault(serial, {"items": [], "current": None, "error": ""})

    def state(self, serial: str) -> dict:
        q = self._queue(serial)
        state = ("halted" if q["error"] else q["current"]["state"] if q["current"]
                 else "waiting" if q["items"] else "empty")
        return {"state": state, "error": q["error"], "current": q["current"], "items": q["items"],
                "last_finished": q.get("last_finished", "")}

    async def _save(self, serial: str) -> None:
        tmp = self.store.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.queues, indent=1))
        tmp.replace(self.store)
        await self.changed(serial)

    @staticmethod
    def _halt(q: dict, reason: str) -> None:
        # The print goes back to the front: the next release repeats it, or the user removes it.
        item, q["current"] = q["current"], None
        q["items"].insert(0, dict(item, state="queued"))
        q["error"] = reason
        log.error("pipeline stopped at %s, plate %s: %s", item["name"], item["plate"], reason)

    async def add(self, serial: str, source: Path, items: list[dict], images: dict[int, bytes | None]) -> None:
        q = self._queue(serial)
        for item in items:
            image = images.get(item["plate"])
            item = dict(item, id=uuid.uuid4().hex, state="queued", image=bool(image))
            if image:
                self.image(item["id"]).write_bytes(image)
            shutil.copyfile(source, self.file(item))
            q["items"].append(item)
        await self._save(serial)

    def file(self, item: dict) -> Path:
        return self.dir / f"{item['id']}.gcode.3mf"

    def find(self, serial: str, item_id: str) -> dict | None:
        q = self._queue(serial)
        return next((i for i in q["items"] + [q["current"]] if i and i["id"] == item_id), None)

    def image(self, item_id: str) -> Path:
        return self.dir / f"{item_id}.png"

    def _delete(self, item: dict) -> None:
        self.file(item).unlink(missing_ok=True)
        self.image(item["id"]).unlink(missing_ok=True)

    async def remove(self, serial: str, item_id: str) -> None:
        """Remove a print; the current one is only forgotten, the printer is not stopped."""
        q = self._queue(serial)
        item = self.find(serial, item_id)
        if item is None:
            raise ValueError("print is not in the pipeline")
        if item is q["current"]:
            self._forget_current(q)
        else:
            q["items"].remove(item)
            self._delete(item)
        if not q["items"]:
            q["error"] = ""
        await self._save(serial)

    def _forget_current(self, q: dict) -> None:
        if q["current"]["state"] == "uploading":
            raise ha.PrinterError("the file is being sent to the printer, try again afterwards")
        log.info("removed from the pipeline: %s, plate %s", q["current"]["name"], q["current"]["plate"])
        self._delete(q["current"])
        q["current"] = None

    async def clear(self, serial: str) -> None:
        """Remove all prints; the printer is not stopped."""
        q = self._queue(serial)
        if q["current"]:
            self._forget_current(q)
        for item in q["items"]:
            self._delete(item)
        q["items"], q["error"] = [], ""
        await self._save(serial)

    async def release(self, serial: str, confirmed: bool = False) -> None:
        """The user confirms an empty plate: start the next print. Also resumes a halted pipeline."""
        printer = ha.printer(serial)
        status = await ha.print_status(serial)
        q = self._queue(serial)

        # Resume a previously failed start (file already on printer).
        if q["current"] and q["current"].get("state") == "start_failed":
            item = q["current"]
            if not confirmed:
                used = ha.used_trays(item, await ha.trays(serial))
                ha.check_materials(used)
            q["error"] = ""
            log.info("%s: retrying print start for %s", printer["name"], item["name"])
            task = asyncio.create_task(self._start(serial, printer, item))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)
            return

        if q["current"]:
            raise ha.PrinterError("a print of the pipeline is still running")
        if not q["items"]:
            raise ha.PrinterError("pipeline is empty")
        if status not in FREE:
            raise ha.PrinterError(f"{printer['name']} is not ready (status: {status})")
        if await ha.control_locked(serial):
            raise ha.PrinterError(f"{printer['name']} blocks print starts: turn on LAN-only and developer mode on the printer")
        item = q["items"][0] if q["items"] else {}
        used = ha.used_trays(item, await ha.trays(serial)) if item else []
        if not confirmed:
            ha.check_materials(used)
        if q["current"] or not q["items"] or q["items"][0] is not item:  # changed while waiting for HA
            raise ha.PrinterError("pipeline has changed, try again")
        q["items"].pop(0)
        item.update(state="uploading", seen=False)
        q["current"], q["error"] = item, ""
        await self._save(serial)
        log.info("%s: starting %s, plate %s (%s)", printer["name"], item["name"], item["plate"],
                 ", ".join(f"{f['type']} from {t['label']}: {t['type'] or '?'} {t['color']}" for f, t in used))
        task = asyncio.create_task(self._start(serial, printer, item))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def _start(self, serial: str, printer: dict, item: dict) -> None:
        q = self._queue(serial)
        try:
            # Size in front as in the cache of ha-bambulab, which otherwise fails to rename *.gcode.3mf and shows no picture.
            size = self.file(item).stat().st_size
            name = f"{size}-{item['name']}_{item['id'][:6]}.gcode.3mf"
            # If file already uploaded from a previous failed attempt, reuse it.
            if "uploaded_name" not in item:
                item["upload"] = await ha.upload(printer, self.file(item), name, lambda percent: item.update(progress=percent))
                item["uploaded_name"] = name
            else:
                name = item["uploaded_name"]
                item["upload"] = "reused"
            await ha.start_print(printer, name, item["plate"], item["use_ams"], item["ams_mapping"], item["options"])
            item.update(state="printing", started=time.time())
            log.info("%s: print sent (upload: %s)", printer["name"], item["upload"])
        except Exception as err:
            # Upload succeeded but start failed: keep item as current, mark for retry.
            if "uploaded_name" in item:
                item.update(state="start_failed", error=str(err))
                q["error"] = f"print start failed: {err} (file on printer, will retry)"
                log.warning("%s: print start failed, file kept on printer: %s", printer["name"], err)
            else:
                self._halt(q, f"print start failed: {err}")
        await self._save(serial)

    async def poll(self) -> None:
        for serial, q in list(self.queues.items()):
            item = q["current"]
            if not item or item["state"] != "printing":
                continue
            status = await ha.print_status(serial)
            if q["current"] is not item:  # removed while waiting for HA
                continue
            if status in ACTIVE:
                if item["seen"]:
                    continue
                item["seen"] = True
            elif status in FREE and item["seen"]:
                if status == "finish":
                    self._delete(item)
                    q["current"], q["last_finished"] = None, item["name"]
                    log.info("print finished: %s, plate %s", item["name"], item["plate"])
                else:
                    self._halt(q, f"{STOPPED} (status: {status})")
            elif status in FREE and time.time() - item["started"] > START_TIMEOUT_S:
                self._halt(q, "printer did not start the print")
            else:
                continue  # start pending, or printer offline/unknown
            await self._save(serial)

    async def run(self) -> None:
        last = ""
        while True:
            try:
                await self.poll()
                last = ""
            except Exception as err:  # HA restarting: keep the state, try again
                if str(err) != last:
                    log.warning("printer status: %s", err)
                last = str(err)
            await asyncio.sleep(POLL_S)
