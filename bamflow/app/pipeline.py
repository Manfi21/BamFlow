"""Print pipeline: one persistent queue per printer; every print is released by the user (empty plate)."""

import asyncio
import json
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


class Pipeline:
    def __init__(self, directory: Path, changed: Callable[[str], Awaitable[None]]):
        directory.mkdir(parents=True, exist_ok=True)
        self.dir = directory
        self.store = directory / "pipeline.json"
        self.changed = changed
        self.queues: dict[str, dict] = json.loads(self.store.read_text()) if self.store.exists() else {}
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
        return {"state": state, "error": q["error"], "current": q["current"], "items": q["items"]}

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

    async def add(self, serial: str, source: Path, items: list[dict], image: bytes | None = None) -> None:
        q = self._queue(serial)
        for item in items:
            item = dict(item, id=uuid.uuid4().hex, state="queued", image=bool(image))
            if image:
                self.image(item["id"]).write_bytes(image)
            shutil.copyfile(source, self._file(item))
            q["items"].append(item)
        await self._save(serial)

    def _file(self, item: dict) -> Path:
        return self.dir / f"{item['id']}.gcode.3mf"

    def image(self, item_id: str) -> Path:
        return self.dir / f"{item_id}.png"

    def _delete(self, item: dict) -> None:
        self._file(item).unlink(missing_ok=True)
        self.image(item["id"]).unlink(missing_ok=True)

    async def remove(self, serial: str, item_id: str) -> None:
        q = self._queue(serial)
        item = next((i for i in q["items"] if i["id"] == item_id), None)
        if item is None:
            raise ValueError("print is not waiting in the pipeline")
        q["items"].remove(item)
        self._delete(item)
        if not q["items"]:
            q["error"] = ""
        await self._save(serial)

    async def release(self, serial: str) -> None:
        """The user confirms an empty plate: start the next print. Also resumes a halted pipeline."""
        printer = ha.printer(serial)
        status = await ha.print_status(serial)
        q = self._queue(serial)
        if q["current"]:
            raise ha.PrinterError("a print of the pipeline is still running")
        if not q["items"]:
            raise ha.PrinterError("pipeline is empty")
        if status not in FREE:
            raise ha.PrinterError(f"{printer['name']} is not ready (status: {status})")
        item = q["items"].pop(0)
        item.update(state="uploading", seen=False)
        q["current"], q["error"] = item, ""
        await self._save(serial)
        task = asyncio.create_task(self._start(serial, printer, item))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def _start(self, serial: str, printer: dict, item: dict) -> None:
        q = self._queue(serial)
        try:
            name = f"{item['name']}_{item['id'][:6]}.gcode.3mf"
            item["upload"] = await ha.upload(printer, self._file(item), name)
            await ha.start_print(printer, name, item["plate"], item["use_ams"], item["ams_mapping"], item["options"])
            item.update(state="printing", started=time.time())
        except Exception as err:  # any failure stops this printer's pipeline
            self._halt(q, f"print start failed: {err}")
        await self._save(serial)

    async def poll(self) -> None:
        for serial, q in list(self.queues.items()):
            item = q["current"]
            if not item or item["state"] != "printing":
                continue
            status = await ha.print_status(serial)
            if status in ACTIVE:
                if item["seen"]:
                    continue
                item["seen"] = True
            elif status in FREE and item["seen"]:
                if status == "finish":
                    self._delete(item)
                    q["current"] = None
                else:
                    self._halt(q, f"print stopped (status: {status})")
            elif status in FREE and time.time() - item["started"] > START_TIMEOUT_S:
                self._halt(q, "printer did not start the print")
            else:
                continue  # start pending, or printer offline/unknown
            await self._save(serial)

    async def run(self) -> None:
        while True:
            try:
                await self.poll()
            except Exception as err:  # HA restarting: keep the state, try again
                print(f"pipeline: {err}", flush=True)
            await asyncio.sleep(POLL_S)
