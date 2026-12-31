"""BamFlow app: ingress web UI + API, slice job queue, HA entities."""

import asyncio
import contextlib
import json
import logging
import os
import re
import shutil
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from urllib.parse import quote

from aiohttp import web

from . import applog, card, files, ha, mesh, slicer, tweaks
from .cloud import BambuCloud, CloudError, spool_warnings
from .mqtt import Entities
from .notify import Notifier
from .pipeline import Pipeline
from .profiles import CLOUD_TYPES, Profiles
from .remote import VERSION, RemoteError, RemoteSlicer
from .switches import Switches, available

DATA = Path(os.environ.get("BAMBU_DATA", "/data"))
PROFILES_DIR = Path(os.environ.get("BAMBU_PROFILES", "/opt/bambustudio/resources/profiles"))
WEB = Path(__file__).parent / "web"
THREE = Path(os.environ.get("THREE_DIR", "/opt/three"))  # three.js for the 3D preview
LOG_FILE = DATA / "bamflow.log"
INGRESS_IP = "172.30.32.2"
MAX_COPIES = 50
SETUP_RETRY_S = 15
STATUS_TTL_S = 2.0
NO_SLICER = "no slicer on this computer: enter a slicer service in the configuration of the app"
CLOUD = "cloud:"  # preset reference prefix for synced presets; system presets are referenced by name
OWN = "own:"  # process presets made in BamFlow: a base preset with changes
BED_TYPES = ["Cool Plate", "Engineering Plate", "High Temp Plate", "Textured PEI Plate", "Supertack Plate"]
log = logging.getLogger(__name__)


class App:
    def __init__(self):
        for d in ("uploads", "jobs"):
            (DATA / d).mkdir(parents=True, exist_ok=True)
        options = _read_json(DATA / "options.json")  # configuration page of the app in HA
        self.theme, self.language = options.get("theme", "system"), options.get("language", "system")
        self.install_card = options.get("install_card", False)
        self.keep_jobs, self.keep_models = options.get("keep_jobs", 10), options.get("keep_models", 20)
        _prune(DATA / "jobs", self.keep_jobs)
        self.profiles = Profiles(PROFILES_DIR)
        url = (options.get("slicer_url") or "").strip()
        self.remote = RemoteSlicer(url, options.get("slicer_key") or "") if url else None
        self.cloud = BambuCloud(DATA / "cloud.json", ha.cloud_account_sync)
        self.settings = _read_json(DATA / "settings.json")
        self.own: dict[str, dict] = _read_json(DATA / "presets.json")
        self.jobs: dict[str, dict] = self.load_jobs()
        self.queue: asyncio.Queue = asyncio.Queue()
        self.downloads: dict[str, int] = {}  # MakerWorld downloads in percent
        self.tasks: set[asyncio.Task] = set()
        self.reads: dict[tuple, tuple[float, asyncio.Task]] = {}  # (kind, serial) -> (valid until, read)
        self.cloud_cache: tuple[float, dict] = (0.0, {})
        self.pipeline = Pipeline(DATA / "pipeline", self.on_pipeline)
        self.notifier = Notifier(options, self.pipeline)
        if saved := _read_json(DATA / "notify.json"):
            self.notifier.change(saved)
        else:  # taken over once from the configuration page, where it was up to 0.3
            _write_json(DATA / "notify.json", self.notifier.saved())
        self.switches = Switches(_read_json(DATA / "switches.json"), _read_json(DATA / "auto_off.json"), lambda auto: _write_json(DATA / "auto_off.json", auto))
        self.entities = Entities(VERSION, self.on_select, self.print_last, self.pipeline.release)

    async def shared(self, key: tuple, read: Callable) -> dict | list:
        """One read of Home Assistant for all open pages. For the display only: decisions about a print read fresh values."""
        until, task = self.reads.get(key, (0.0, None))
        if task is None or (task.done() and time.monotonic() >= until):
            task = asyncio.create_task(read())
            self.reads[key] = (time.monotonic() + STATUS_TTL_S, task)
        return await asyncio.shield(task)  # a closed page does not cancel it for the others

    # --- presets -----------------------------------------------------------------------------------------------

    async def cloud_presets(self) -> dict[str, list[dict]]:
        if not self.cloud.logged_in:
            return {}
        stamp, cached = self.cloud_cache
        if time.monotonic() - stamp > 300:
            try:
                cached = await self.cloud.presets()
            except CloudError as err:
                log.warning("synced presets: %s", err)
            self.cloud_cache = (time.monotonic(), cached)
        return cached

    async def preset_refs(self, ptype: str, machine: str | None) -> list[str]:
        system_machine = await self.system_name("machine", machine) if machine else None
        refs = self.profiles.names(ptype, system_machine)
        group = next(g for g, t in CLOUD_TYPES.items() if t == ptype)
        cloud = [CLOUD + p["name"] for p in (await self.cloud_presets()).get(group, [])]
        own = [OWN + name for name, p in self.own.items() if not system_machine or p["base"] in cloud + refs] if ptype == "process" else []
        return own + cloud + refs

    async def load_preset(self, ptype: str, ref: str) -> tuple[dict, dict]:
        """Raw preset data and its user-preset parents."""
        if ref.startswith(OWN):
            if ptype != "process" or ref[len(OWN):] not in self.own:
                raise ValueError(f"own preset not found: {ref[len(OWN):]}")
            return await self.own_preset(self.own[ref[len(OWN):]])
        if not ref.startswith(CLOUD):
            return self.profiles.raw(ptype, ref), {}
        group = next(g for g, t in CLOUD_TYPES.items() if t == ptype)
        name = ref[len(CLOUD):]
        entry = next((p for p in (await self.cloud_presets()).get(group, []) if p["name"] == name), None)
        if entry is None:
            raise CloudError(f"synced {ptype} preset not found: {name}")
        return await self.cloud.preset_chain(entry["setting_id"], group)

    async def own_preset(self, preset: dict) -> tuple[dict, dict]:
        base, user = await self.load_preset("process", preset["base"])
        changes = tweaks.complete(preset["changes"], tweaks.DEFAULTS | self.profiles.flatten("process", base, user))
        parent = preset["base"].removeprefix(CLOUD)
        if preset["base"].startswith(CLOUD):
            user = user | {parent: base}
        return {"name": preset["name"], "from": "User", "inherits": parent} | changes, user

    async def save_own(self, old: str, preset: dict) -> None:
        name = preset["name"]
        if name != old and name in self.own:
            raise ValueError("a preset with this name exists")
        await self.own_preset(preset)  # the base must exist
        own = {k: v for k, v in self.own.items() if k != old} | {name: preset}
        await self.store_own(own, old, OWN + name)

    async def delete_own(self, name: str) -> None:
        await self.store_own({k: v for k, v in self.own.items() if k != name}, name, "")

    async def store_own(self, own: dict[str, dict], old: str, ref: str) -> None:
        self.own = dict(sorted(own.items()))
        _write_json(DATA / "presets.json", self.own)
        if old and self.settings.get("process") == OWN + old:  # the default follows a new name
            self.settings["process"] = ref
            _write_json(DATA / "settings.json", self.settings)
        await self.publish_selects()

    async def system_name(self, ptype: str, ref: str) -> str:
        if not ref.startswith((CLOUD, OWN)):
            return ref
        data, user = await self.load_preset(ptype, ref)
        return self.profiles.system_parent(data, user)

    async def write_preset(self, ptype: str, ref: str, path: Path) -> Path:
        data, user = await self.load_preset(ptype, ref)
        path.write_text(json.dumps(self.profiles.full_config(ptype, data, user), indent=1))
        return path

    def job_process(self, info: dict, process: str | None, machine_sys: str) -> str | None:
        """Process preset of a job; None keeps the settings of the 3MF."""
        embedded = info.get("process") if info["kind"] == "3mf" else None
        if not process and embedded and not self.profiles.compatible("process", embedded, machine_sys):
            # 3MF made for another printer: same process for the target, as the GUI does. A compatible
            # embedded process is kept, including the project's own changes (e.g. MakerWorld profiles).
            process = self.profiles.equivalent("process", embedded, machine_sys)
        return process

    async def process_settings(self, src: Path, info: dict, process: str | None, machine_sys: str) -> dict:
        """Process settings a job gets without changes."""
        process = self.job_process(info, process, machine_sys)
        project = await asyncio.to_thread(slicer.project_settings, src) if info.get("process") else {}
        if not process:
            return tweaks.DEFAULTS | project
        settings = tweaks.DEFAULTS | self.profiles.flatten("process", *await self.load_preset("process", process))
        # The slicer keeps the project's own changes when it applies a preset.
        own = (project.get("different_settings_to_system") or [""])[0].split(";")
        return settings | {k: project[k] for k in own if k in project}

    # --- jobs --------------------------------------------------------------------------------------------------

    def load_jobs(self) -> dict[str, dict]:
        """Jobs of earlier runs."""
        jobs = {}
        for path in (DATA / "jobs").glob("*/job.json"):
            try:
                job = json.loads(path.read_text())
            except ValueError as err:
                log.warning("%s not readable: %s", path, err)
                continue
            if job["state"] not in ("done", "error"):
                job.update(state="error", message="app restarted during the job", step="")
            if job.get("output") and not Path(job["output"]).exists():
                job["output"] = None
            jobs[job["id"]] = job
        return jobs

    def save_job(self, job: dict) -> None:
        path = DATA / "jobs" / job["id"] / "job.json"
        path.parent.mkdir(exist_ok=True)
        _write_json(path, job)

    def delete_jobs(self, ids: list[str]) -> None:
        for job_id in ids:
            if self.jobs[job_id]["state"] not in ("done", "error"):
                raise ValueError("job is still running")
            del self.jobs[job_id]
            shutil.rmtree(DATA / "jobs" / job_id, ignore_errors=True)

    async def update(self, job: dict, state: str, progress: int, message: str) -> None:
        job.update(state=state, progress=progress, message=message, step="")
        log.log(logging.ERROR if state == "error" else logging.INFO, "%s: %s", job["file"], message)
        self.save_job(job)
        await self.entities.publish_job(job)

    def slicing_progress(self, job: dict) -> Callable[[int, str], None]:
        published = time.monotonic()

        def report(percent: int, step: str) -> None:
            nonlocal published
            job.update(progress=5 + percent * 90 // 100, step=step)
            if time.monotonic() - published >= 2:  # HA entity
                published = time.monotonic()
                task = asyncio.create_task(self.entities.publish_job(job))
                self.tasks.add(task)
                task.add_done_callback(self.tasks.discard)
        return report

    async def run_slicer(self, job: dict, src: Path, out: Path, plate: int, settings: list[Path], filaments: list[Path | None],
                         bed_type: str | None, arrange: bool, clones: int = 1) -> Path:
        args = (src, out, plate, settings, filaments, bed_type, arrange, clones)
        if self.remote:
            return await self.remote.slice(*args, self.slicing_progress(job))
        if not Path(slicer.BAMBU_STUDIO).exists():
            raise RemoteError(NO_SLICER)
        return await slicer.run(slicer.build_command(*args), out, self.slicing_progress(job))

    async def check_slicer(self) -> None:
        """Shows a wrong configuration in the log at the start, not only with the first job."""
        try:
            if self.remote:
                await self.remote.check()
                log.info("slicer service %s connected", self.remote.url)
            elif not Path(slicer.BAMBU_STUDIO).exists():
                raise RemoteError(NO_SLICER)
        except RemoteError as err:
            log.warning("%s", err)

    async def worker(self) -> None:
        while True:
            job = await self.queue.get()
            try:
                if not job.get("output"):
                    await self.slice(job)
                if job["print"]:
                    await self.enqueue(job)
                else:
                    await self.update(job, "done", 100, "sliced")
                self.notifier.job(job)
            except Exception as err:  # every failure ends the job visibly
                await self.update(job, "error", job["progress"], str(err))
                self.notifier.job(job)
            finally:
                self.queue.task_done()

    async def slice(self, job: dict) -> None:
        await self.update(job, "slicing", 2, "preparing presets")
        src = Path(job["source"])
        out = DATA / "jobs" / job["id"]
        out.mkdir(parents=True, exist_ok=True)
        (out / "slicer.log").write_text(f"{job['file']}\n")  # title in the log tab
        info = await asyncio.to_thread(slicer.project_info, src)
        notes = []
        machine_sys = await self.system_name("machine", job["machine"])
        settings = [await self.write_preset("machine", job["machine"], out / "machine.json")]

        process = self.job_process(info, job.get("process"), machine_sys)
        if process and not job.get("process"):
            notes.append(f"process {info['process']} -> {process}")
        if not process and info["kind"] == "stl":
            raise ValueError("STL needs a process preset")
        if process:
            settings.append(await self.write_preset("process", process, out / "process.json"))
        if job.get("tweaks"):
            changes = tweaks.complete(job["tweaks"], await self.process_settings(src, info, process, machine_sys))
            notes += [f"{k} = {v}" for k, v in changes.items()]
            if process:
                _write_json(out / "process.json", json.loads((out / "process.json").read_text()) | changes)
            if info["kind"] == "3mf":
                src = out / "changed.3mf"
                await asyncio.to_thread(tweaks.patch_3mf, Path(job["source"]), src, changes)

        filaments: list[Path | None] = []
        refs = job.get("filaments") or []
        if info["kind"] == "stl":
            if not refs or not refs[0]:
                raise ValueError("STL needs a filament preset")
            preset = await self.write_preset("filament", refs[0], out / "filament_1.json")
            if color := await self.tray_color(job):
                _write_json(preset, json.loads(preset.read_text()) | {"filament_colour": [color]})
            filaments.append(preset)
        else:
            for i, f in enumerate(info["filaments"]):
                ref = refs[i] if i < len(refs) else None
                if not ref and f["preset"] and not self.profiles.compatible("filament", f["preset"], machine_sys):
                    ref = self.profiles.equivalent("filament", f["preset"], machine_sys)
                    if ref:
                        notes.append(f"filament {i + 1}: {f['preset']} -> {ref}")
                filaments.append(await self.write_preset("filament", ref, out / f"filament_{i + 1}.json") if ref else None)

        bed_type = job.get("bed_type") or None
        if not bed_type and info["kind"] == "stl":
            bed_type = self.profiles.machine_model(machine_sys).get("default_bed_type")

        copies = job["copies"]
        stl = info["kind"] == "stl"
        message = "slicing" + (f" ({'; '.join(notes)})" if notes else "")
        await self.update(job, "slicing", 5, message)
        plates = []
        if copies > 1:
            expected, copies_src = copies, src
            if not stl:
                copies_src = out / "copies.3mf"
                expected = await asyncio.to_thread(slicer.multiply_3mf, src, copies_src, job["plate"], copies)
            # Copies may need several plates (0 = all).
            try:
                output = await self.run_slicer(job, copies_src, out, 0, settings, filaments, bed_type, True, copies if stl else 1)
                plates = await asyncio.to_thread(slicer.slice_reports, output)
            except slicer.SliceError as err:
                log.warning("%s: copies not arranged: %s", job["file"], err)
            # The slicer drops objects it cannot arrange without an error.
            if sum(p["objects"] for p in plates) != expected:
                plates = []
                await self.update(job, "slicing", 5, "copies cannot be arranged, one print per copy")
        if not plates:
            output = await self.run_slicer(job, src, out, job["plate"], settings, filaments, bed_type, stl)
            plates = [await asyncio.to_thread(slicer.slice_report, output, job["plate"])] * copies
        images = await asyncio.to_thread(self.missing_images, job, output)
        await asyncio.to_thread(slicer.complete_output, output, self.profiles.machine_model(machine_sys).get("model_id", ""), images)
        job["output"] = str(output)
        job["slicer_warnings"] = job["warnings"] = slicer.log_messages((out / "slicer.log").read_text(errors="replace"))
        for warning in job["warnings"]:
            log.warning("%s: %s", job["file"], warning)
        job["report"] = {
            "prediction_s": sum(p["prediction_s"] for p in plates),
            "weight_g": round(sum(p["weight_g"] for p in plates), 2),
            "plates": plates,
        }
        report = dict(job["report"], file=job["file"])
        await self.entities.publish_report(report)
        # Own copy: job directories are pruned, "Print last job" must keep working.
        files.link(output, DATA / "last_job.gcode.3mf")
        _write_json(DATA / "last_job.json", dict(job, output=str(DATA / "last_job.gcode.3mf")))
        await self.update(job, "sliced", 95, "sliced")

    @staticmethod
    async def tray_color(job: dict) -> str:
        """Color of the chosen tray for an STL; without it the slicer uses its default green."""
        if not job["printer"] or not job["mapping"]:
            return ""
        try:
            return next((t["color"] for t in await ha.trays(job["printer"]) if t["slot"] == job["mapping"][0]), "")
        except Exception as err:  # only the color is missing
            log.warning("%s: tray color not read: %s", job["file"], err)
            return ""

    @staticmethod
    def missing_images(job: dict, output: Path) -> dict[str, bytes]:
        """Images for plates without one: drawn from the model, else the picture of the project."""
        images = {}
        for plate in slicer.plates_without_image(output):
            try:
                from . import render  # numpy does not load on every CPU; the app must start anyway
                pictures = render.plate_picture(mesh.plate_mesh(output, plate))
            except Exception as err:  # a missing image must not stop the job
                log.warning("%s: no picture of plate %s: %s", job["file"], plate, err)
                picture = slicer.plate_image(Path(job["source"]), job["plate"])
                pictures = {512: picture, 128: picture} if picture else {}
            for size, suffix in ((512, ""), (128, "_small")):
                if size in pictures:
                    images[f"Metadata/plate_{plate}{suffix}.png"] = pictures[size]
        return images

    async def enqueue(self, job: dict) -> None:
        """Every plate becomes one print of the printer's pipeline."""
        serial = job["printer"]
        name = ha.printer(serial)["name"]
        items = []
        for p in job["report"]["plates"]:
            use_ams, ams_mapping = ha.ams_arguments(job["mapping"], [f["id"] for f in p["filaments"]])
            items.append({"name": _safe(Path(job["file"]).stem), "plate": p["plate"], "objects": p["objects"],
                          "prediction_s": p["prediction_s"], "weight_g": p["weight_g"], "use_ams": use_ams,
                          "ams_mapping": ams_mapping, "options": job["options"], "filaments": p["filaments"]})
        was_empty = self.pipeline.state(serial)["state"] == "empty"
        output = Path(job["output"])
        images = {i["plate"]: await asyncio.to_thread(slicer.plate_image, output, i["plate"]) for i in items}
        await self.pipeline.add(serial, output, items, images)
        message = f"{len(items)} plate(s) added to the pipeline of {name}"
        if job["print"] == "now":
            try:
                if not was_empty:
                    raise ha.PrinterError("other prints are waiting")
                await self.pipeline.release(serial)
                message += ", first print starting"
            except ha.PrinterError as err:
                message += f", not started: {err}"
        job["warnings"] = job.get("slicer_warnings", []) + await self.check_spools(job)
        await self.update(job, "done", 100, message)

    async def check_spools(self, job: dict) -> list[str]:
        """Compare the filament of all plates with the library; a failed check never blocks a print."""
        if not self.cloud.logged_in:
            return []
        needed: dict = {}
        for p in job["report"]["plates"]:
            for f in p["filaments"]:
                slot = job["mapping"][f["id"] - 1]
                needed[slot] = needed.get(slot, 0) + f["used_g"]
        try:
            return spool_warnings(needed, await ha.trays(job["printer"]), await self.cloud.filaments())
        except Exception as err:
            return [f"filament library not checked: {err}"]

    async def on_pipeline(self, serial: str) -> None:
        self.notifier.pipeline_changed(serial)
        warning = await self.material_warning(serial)
        await self.entities.publish_pipeline(serial, self.pipeline.state(serial), warning)

    async def material_warning(self, serial: str) -> str:
        """Another material than sliced in a tray of the next print."""
        items = self.pipeline.state(serial)["items"]
        if not items:
            return ""
        try:
            async with asyncio.timeout(5):
                ha.check_materials(ha.used_trays(items[0], await ha.trays(serial)))
        except ha.ConfirmError as err:
            return str(err)
        except Exception as err:  # only the attribute is missing
            log.warning("material of the next print not checked: %s", err or type(err).__name__)
        return ""

    async def refresh_pipelines(self) -> None:
        """Spools can be changed while prints are waiting."""
        while True:
            await asyncio.sleep(60)
            for serial in [s for s, q in self.pipeline.queues.items() if q["items"]]:
                await self.on_pipeline(serial)

    def add_job(self, job: dict) -> dict:
        job.update(id=uuid.uuid4().hex, state="queued", progress=0, message="queued", created=time.time())
        self.jobs[job["id"]] = job
        if job.get("output"):  # printed again: own copy, the earlier job can be deleted
            earlier, own = Path(job["output"]), DATA / "jobs" / job["id"]
            own.mkdir()
            job["output"] = str(own / "result.gcode.3mf")
            files.link(earlier, own / "result.gcode.3mf")
            if (earlier.parent / "slicer.log").exists():
                shutil.copyfile(earlier.parent / "slicer.log", own / "slicer.log")
            else:
                (own / "slicer.log").write_text(f"{job['file']}\nprinted without slicing\n")
        self.save_job(job)
        old = sorted(self.jobs.values(), key=lambda j: j["created"])[:-self.keep_jobs]
        self.delete_jobs([j["id"] for j in old if j["state"] in ("done", "error")])
        self.queue.put_nowait(job)
        return job

    async def print_last(self) -> None:
        last = _read_json(DATA / "last_job.json")
        if not last.get("output") or not Path(last["output"]).exists():
            log.warning("print last job: no sliced job available")
            return
        last = {k: v for k, v in last.items() if k not in ("id", "state", "progress", "message")}
        self.add_job(dict(last, print="now"))

    async def ha_entities(self) -> None:
        """Entities in HA; set up again until it works, e.g. while HA still starts."""
        last = ""
        while True:
            try:
                credentials = await ha.mqtt_credentials()
                printers = await ha.printers()
                await self.entities.setup()
                await self.publish_selects()
                for p in printers:
                    await self.entities.setup_pipeline(p["serial"], p["name"])
                    await self.on_pipeline(p["serial"])
                break
            except Exception as err:
                if str(err) != last:
                    log.warning("entities in Home Assistant not set up, trying again: %s", err or type(err).__name__)
                last = str(err)
            await asyncio.sleep(SETUP_RETRY_S)
        await asyncio.gather(self.entities.run(credentials), self.refresh_pipelines())

    # --- defaults / selects ------------------------------------------------------------------------------------

    async def on_select(self, key: str, value: str) -> None:
        if key == "printer":
            printers = await ha.printers()
            value = next((p["serial"] for p in printers if p["name"] == value), "")
        self.settings[key] = value
        _write_json(DATA / "settings.json", self.settings)
        await self.publish_selects()

    async def publish_selects(self) -> None:
        try:
            printers = await ha.printers()
        except ha.PrinterError as err:  # the choice is saved, only the entities in HA are missing
            log.warning("selects in Home Assistant not updated: %s", err)
            return
        machine = self.settings.get("machine")
        options = {
            "printer": [p["name"] for p in printers],
            "machine": await self.preset_refs("machine", None),
            "process": await self.preset_refs("process", machine) if machine else [],
            "filament": await self.preset_refs("filament", machine) if machine else [],
        }
        values = dict(self.settings)
        values["printer"] = next((p["name"] for p in printers if p["serial"] == self.settings.get("printer")), "")
        await self.entities.publish_selects(options, values)


def _safe(name: str) -> str:
    return re.sub(r"[^\w.-]+", "_", name)[:60] or "model"


def _read_json(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text())
    except Exception as err:
        log.warning("%s unreadable, using defaults: %s", path.name, err)
        return {}


def _write_json(path: Path, data: dict) -> None:
    tmp = path.with_name(f"{path.name}.tmp")  # a crash while writing must not damage the file
    tmp.write_text(json.dumps(data, indent=1))
    tmp.replace(path)


def _prune(directory: Path, keep: int, used: set[str] = frozenset()) -> None:
    entries = sorted(directory.iterdir(), key=lambda p: -p.stat().st_mtime)
    for old in entries[keep:]:
        if old.name not in used:
            shutil.rmtree(old, ignore_errors=True)


def _sanitize_error(err: Exception) -> str:
    """Return a client-safe error message, log full detail server-side."""
    msg = str(err)
    # Hide file paths, internal details
    msg = re.sub(r"/data/[^:\s]+", "<path>", msg)
    msg = re.sub(r"/homeassistant/[^:\s]+", "<path>", msg)
    msg = re.sub(r"/media/[^:\s]+", "<path>", msg)
    msg = re.sub(r"/opt/[^:\s]+", "<path>", msg)
    return msg


# --- HTTP API ----------------------------------------------------------------------------------------------------

routes = web.RouteTableDef()
APP = web.AppKey("app", App)
TASKS = web.AppKey("tasks", list)


@web.middleware
async def guard(request: web.Request, handler):
    # Ingress only: other apps on the internal network must not reach the API.
    if os.environ.get("SUPERVISOR_TOKEN") and request.remote != INGRESS_IP:
        raise web.HTTPForbidden()
    try:
        response = await handler(request)
        # Revalidate, so that an app update does not run with cached scripts.
        response.headers.setdefault("Cache-Control", "no-cache")
        return response
    except (ValueError, KeyError, CloudError, ha.PrinterError, slicer.SliceError) as err:
        log.warning("%s %s: %s", request.method, request.path, err)
        return web.json_response({"error": _sanitize_error(err), "confirm": isinstance(err, ha.ConfirmError)}, status=400)


@routes.get("/")
async def index(request):
    app: App = request.app[APP]
    page = (WEB / "index.html").read_text().replace("<html ", f'<html data-theme="{app.theme}" data-lang="{app.language}" ', 1)
    return web.Response(text=page, content_type="text/html")


@routes.get("/api/meta")
async def meta(request):
    app: App = request.app[APP]
    printers = await ha.printers()
    return web.json_response({
        "version": VERSION,
        "printers": [{k: p[k] for k in ("serial", "name", "device_type")} for p in printers],
        "settings": app.settings,
        "cloud": {"logged_in": app.cloud.logged_in,
                  "own": bool(app.cloud.state) and app.cloud.account == app.cloud.state,
                  "expired": bool(app.cloud.rejected) and not app.cloud.logged_in,
                  "pending": app.cloud.pending.get("step", "")},
        "bed_types": BED_TYPES,
    })


@routes.get("/api/presets")
async def presets(request):
    app: App = request.app[APP]
    ptype = request.query["type"]
    if ptype not in CLOUD_TYPES.values():
        raise ValueError("invalid preset type")
    return web.json_response(await app.preset_refs(ptype, request.query.get("machine") or None))


@routes.get("/api/filament-types")
async def filament_types(request):
    """Filaments a tray can be set to: those for the machine preset, all if it is unknown."""
    profiles = request.app[APP].profiles
    return web.json_response(list((profiles.filaments(request.query.get("machine")) or profiles.filaments()).values()))


@routes.get("/api/bed")
async def bed(request):
    """Print bed of a machine preset for the 3D preview."""
    app: App = request.app[APP]
    machine = app.profiles.flatten("machine", *await app.load_preset("machine", request.query["machine"]))
    return web.json_response({"bed": slicer.bed_area(machine)})


@routes.get("/api/tweaks")
async def tweak_settings(request):
    """Changeable process settings with their value for a model and preset, or only for a preset."""
    app: App = request.app[APP]
    machine_sys = await app.system_name("machine", request.query["machine"])
    if request.query.get("file_id"):
        src = _upload_path(request.query["file_id"])
        values = await app.process_settings(src, await asyncio.to_thread(slicer.project_info, src), request.query.get("process") or None, machine_sys)
    else:
        values = tweaks.DEFAULTS | app.profiles.flatten("process", *await app.load_preset("process", request.query["process"]))
    return web.json_response({
        key: {"value": str(values.get(key, "")).removesuffix("%"), "rule": rule}
        for key, rule in tweaks.spec(app.profiles.resolve("machine", machine_sys)).items()
    })


@routes.get("/api/own-presets")
async def own_presets(request):
    presets = request.app[APP].own.values()
    return web.json_response([dict(p, changes={k: v.removesuffix("%") for k, v in p["changes"].items()}) for p in presets])


@routes.post("/api/own-presets")
async def save_own_preset(request):
    """Create a process preset, or change the one named "old"."""
    app: App = request.app[APP]
    body = await request.json()
    name = str(body.get("name") or "").strip()
    if not re.fullmatch(r"[^\x00-\x1f\"\\/;<>]{1,60}", name):
        raise ValueError("invalid preset name")
    if body["base"].startswith(OWN):
        raise ValueError("an own preset cannot be the base")
    machine_sys = await app.system_name("machine", body["machine"])
    changes = tweaks.parse(body.get("tweaks") or {}, app.profiles.resolve("machine", machine_sys))
    await app.save_own(str(body.get("old") or ""), {"name": name, "machine": body["machine"], "base": body["base"], "changes": changes})
    return web.json_response({"status": "ok"})


@routes.delete("/api/own-presets")
async def delete_own_preset(request):
    await request.app[APP].delete_own(request.query["name"])
    return web.json_response({"status": "ok"})


@routes.get("/api/notify")
async def notify_settings(request):
    saved = request.app[APP].notifier.saved()
    found = await ha.phones()
    missing = [{"action": p, "name": p} for p in saved["phones"] if p not in {f["action"] for f in found}]
    return web.json_response(dict(saved, available=found + missing))


@routes.post("/api/notify")
async def save_notify(request):
    saved = request.app[APP].notifier.change(await request.json())
    _write_json(DATA / "notify.json", saved)
    return web.json_response(saved)


@routes.post("/api/notify/test")
async def test_notify(request):
    await request.app[APP].notifier.test()
    return web.json_response({"status": "ok"})


@routes.get("/api/entities")
async def entities(request):
    return web.json_response(await available())


@routes.get("/api/switches")
async def switches(request):
    return web.json_response(request.app[APP].switches.saved())


@routes.post("/api/switches")
async def save_switches(request):
    body = await request.json()
    saved = request.app[APP].switches.change(body.get("plugs") or {}, body.get("lights") or [])
    _write_json(DATA / "switches.json", saved)
    request.app[APP].reads.clear()
    return web.json_response(saved)


@routes.post("/api/settings")
async def settings(request):
    app: App = request.app[APP]
    body = await request.json()
    app.settings.update({k: v for k, v in body.items() if k in ("printer", "machine", "process", "filament")})
    _write_json(DATA / "settings.json", app.settings)
    await app.publish_selects()
    return web.json_response(app.settings)


@routes.post("/api/cloud/login")
async def cloud_login(request):
    app: App = request.app[APP]
    body = await request.json()
    status = await app.cloud.login(body["email"], body["password"], body.get("region", "global"))
    app.cloud_cache = (0.0, {})
    return web.json_response({"status": status})


@routes.post("/api/cloud/code")
async def cloud_code(request):
    app: App = request.app[APP]
    status = await app.cloud.submit_code((await request.json())["code"])
    app.cloud_cache = (0.0, {})
    await app.publish_selects()
    return web.json_response({"status": status})


@routes.post("/api/cloud/logout")
async def cloud_logout(request):
    app: App = request.app[APP]
    app.cloud.logout()
    app.cloud_cache = (0.0, {})
    await app.publish_selects()
    return web.json_response({"status": "ok"})


def _new_upload_dir(app: App) -> tuple[str, Path]:
    waiting = {j["file_id"] for j in app.jobs.values() if j["state"] not in ("done", "error")}
    _prune(DATA / "uploads", app.keep_models - 1, waiting)
    file_id = uuid.uuid4().hex
    path = DATA / "uploads" / file_id
    path.mkdir()
    return file_id, path


@routes.post("/api/upload")
async def upload(request):
    reader = await request.multipart()
    field = await reader.next()
    if field is None or field.name != "file" or not field.filename:
        raise ValueError("no file")
    name = _safe(Path(field.filename).stem) + Path(field.filename).suffix.lower()
    if Path(name).suffix not in (".stl", ".3mf"):
        raise ValueError("only .stl and .3mf files")
    expected = request.content_length or 0
    files.check_size(expected)
    file_id, directory = _new_upload_dir(request.app[APP])
    try:
        files.check_space(directory, expected)
        with (directory / name).open("wb") as f:
            while chunk := await field.read_chunk(1 << 20):
                f.write(chunk)
                files.check_size(f.tell())
        info = await asyncio.to_thread(_file_info, file_id, directory / name)
    except BaseException:
        shutil.rmtree(directory, ignore_errors=True)
        raise
    return web.json_response(info)


@routes.post("/api/makerworld")
async def makerworld(request):
    app: App = request.app[APP]
    if not app.cloud.logged_in:
        raise CloudError("MakerWorld download needs a Bambu account login")
    body = await request.json()
    progress_id = str(body.get("progress_id", ""))
    file_id, directory = _new_upload_dir(app)
    try:
        path = await app.cloud.makerworld_download(
            body["url"], directory, lambda percent: app.downloads.update({progress_id: percent}))
        info = await asyncio.to_thread(_file_info, file_id, path)
    except BaseException:
        shutil.rmtree(directory, ignore_errors=True)
        raise
    finally:
        app.downloads.pop(progress_id, None)
    return web.json_response(info)


@routes.get("/api/makerworld/progress/{id}")
async def makerworld_progress(request):
    return web.json_response({"percent": request.app[APP].downloads.get(request.match_info["id"], 0)})


@routes.get("/api/makerworld/search")
async def makerworld_search(request):
    app: App = request.app[APP]
    return web.json_response(await app.cloud.makerworld_search(request.query["q"], int(request.query.get("offset", 0)), request.query.get("sort", "")))


@routes.get("/api/makerworld/users")
async def makerworld_users(request):
    app: App = request.app[APP]
    return web.json_response(await app.cloud.makerworld_users(request.query["q"], int(request.query.get("offset", 0))))


@routes.get("/api/makerworld/users/{uid}")
async def makerworld_uploads(request):
    app: App = request.app[APP]
    q = request.query
    return web.json_response(await app.cloud.makerworld_uploads(int(request.match_info["uid"]), int(q.get("offset", 0)), q.get("sort", "")))


@routes.get("/api/makerworld/favorites")
async def makerworld_favorites(request):
    app: App = request.app[APP]
    return web.json_response(await app.cloud.makerworld_favorites(int(request.query.get("offset", 0))))


@routes.get("/api/filaments")
async def filaments(request):
    app: App = request.app[APP]
    return web.json_response(await app.cloud.filaments())


@routes.get("/api/makerworld/design/{id}")
async def makerworld_model(request):
    app: App = request.app[APP]
    return web.json_response(await app.cloud.makerworld_model(int(request.match_info["id"])))


def _file_info(file_id: str, path: Path) -> dict:
    try:
        info = slicer.project_info(path)
    except files.TooLarge:
        raise
    except Exception as err:
        raise ValueError(f"cannot read {path.name}: {err}")
    return dict(info, file_id=file_id, file=path.name)


def _upload_path(file_id: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{32}", file_id or ""):
        raise ValueError("invalid file id")
    files = list((DATA / "uploads" / file_id).glob("*"))
    if not files:
        raise ValueError("uploaded file not found")
    return files[0]


def _image(data: bytes | None) -> web.Response:
    if not data:
        raise web.HTTPNotFound()
    return web.Response(body=data, content_type="image/png", headers={"Cache-Control": "private, max-age=86400"})


@routes.get("/api/files/{id}/image")
async def file_image(request):
    path = _upload_path(request.match_info["id"])
    return _image(await asyncio.to_thread(slicer.plate_image, path, int(request.query.get("plate", 1))))


@routes.get("/api/files/{id}/stl")
async def file_stl(request):
    path = _upload_path(request.match_info["id"])
    if path.suffix != ".stl":
        raise ValueError("not an STL file")
    return web.FileResponse(path, headers={"Content-Type": "model/stl"})


@routes.get("/api/files/{id}/mesh")
async def file_mesh(request):
    path = _upload_path(request.match_info["id"])
    response = web.json_response(await asyncio.to_thread(mesh.plate_mesh, path, int(request.query.get("plate", 1))))
    response.enable_compression()
    return response


@routes.get("/api/mapping")
async def mapping(request):
    """AMS trays of the printer and the suggested tray per filament."""
    app: App = request.app[APP]
    q = request.query
    info = await asyncio.to_thread(slicer.project_info, _upload_path(q["file_id"]))
    filaments = info["filaments"]
    if info["kind"] == "stl" and q.get("filament"):
        data, user = await app.load_preset("filament", q["filament"])
        f = app.profiles.flatten("filament", data, user)
        filaments = [{"type": (f.get("filament_type") or [""])[0], "color": (f.get("default_filament_colour") or [""])[0]}]
    trays = await ha.trays(q["printer"])
    return web.json_response({"trays": trays, "filaments": filaments, "suggestion": ha.suggest_mapping(filaments, trays)})


def _print_mode(body: dict) -> str:
    """"" = slice only, "queue" = add to the pipeline, "now" = add and start if the printer is free."""
    mode = body.get("print") or ""
    if mode not in ("", "queue", "now"):
        raise ValueError("invalid print mode")
    return mode


@routes.post("/api/jobs")
async def create_job(request):
    app: App = request.app[APP]
    body = await request.json()
    source = _upload_path(body["file_id"])
    if not body.get("machine"):
        raise ValueError("machine preset required")
    printer = body.get("printer") or app.settings.get("printer", "")
    mode = _print_mode(body)
    copies = int(body.get("copies") or 1)
    if not 1 <= copies <= MAX_COPIES:
        raise ValueError(f"copies must be 1 to {MAX_COPIES}")
    if mode and not printer:
        raise ValueError("printer required")
    machine_sys = await app.system_name("machine", body["machine"])
    job = app.add_job({
        "tweaks": tweaks.parse(body.get("tweaks") or {}, app.profiles.resolve("machine", machine_sys)),
        "file_id": body["file_id"],
        "source": str(source),
        "file": source.name,
        "printer": printer,
        "machine": body["machine"],
        "process": body.get("process") or None,
        "filaments": body.get("filaments") or [],
        "bed_type": body.get("bed_type") or None,
        "plate": int(body.get("plate") or 1),
        "copies": copies,
        "print": mode,
        "mapping": body.get("mapping") or [],
        "options": body.get("options") or {},
    })
    return web.json_response(job)


@routes.post("/api/files/{id}/print")
async def print_file(request):
    """Print the plates of a file that is already sliced."""
    app: App = request.app[APP]
    body = await request.json()
    source = _upload_path(request.match_info["id"])
    info = await asyncio.to_thread(_stored_info, source)
    plates = [p for p in info["sliced"] if p["plate"] in body["plates"]]
    if not plates:
        raise ValueError("no sliced plate chosen")
    mapping = body.get("mapping") or []
    for p in plates:
        ha.ams_arguments(mapping, [f["id"] for f in p["filaments"]])
    return web.json_response(app.add_job({
        "file_id": request.match_info["id"], "source": str(source), "output": str(source), "file": source.name,
        "printer": ha.printer(body["printer"])["serial"], "machine": info["machine"], "plate": plates[0]["plate"], "copies": 1,
        "print": _print_mode(body) or "queue", "mapping": mapping, "options": body.get("options") or {},
        "report": {"prediction_s": sum(p["prediction_s"] for p in plates), "weight_g": round(sum(p["weight_g"] for p in plates), 2),
                   "plates": plates},
    }))


@routes.get("/api/jobs")
async def list_jobs(request):
    app: App = request.app[APP]
    return web.json_response(sorted(app.jobs.values(), key=lambda j: -j["created"]))


@routes.post("/api/jobs/{id}/print")
async def print_job(request):
    app: App = request.app[APP]
    job = app.jobs.get(request.match_info["id"])
    if not job or not job.get("output"):
        raise ValueError("job has no sliced file")
    body = await request.json()
    new = {k: v for k, v in job.items() if k not in ("id", "state", "progress", "message")}
    new.update(print=_print_mode(body) or "queue", printer=body.get("printer") or job["printer"],
               mapping=body.get("mapping") or job["mapping"], options=body.get("options") or job["options"])
    return web.json_response(app.add_job(new))


@routes.get("/api/pipeline")
async def list_pipeline(request):
    app: App = request.app[APP]
    printers = await ha.printers()
    return web.json_response([dict(app.pipeline.state(p["serial"]), serial=p["serial"], name=p["name"])
                              for p in printers])


@routes.get("/api/pipeline/{serial}/{item}/image")
async def print_image(request):
    app: App = request.app[APP]
    item = app.pipeline.find(request.match_info["serial"], request.match_info["item"])
    path = app.pipeline.image(item["id"]) if item else None
    return _image(path.read_bytes() if path and path.exists() else None)


async def _gcode(path: Path, plate: int) -> web.Response:
    data, compressed = await asyncio.to_thread(slicer.gcode_data, path, plate)
    try:
        bed = slicer.bed_area(await asyncio.to_thread(slicer.project_settings, path))
    except (KeyError, ValueError):  # G-code without a project: only the bed is not shown
        bed = None
    return web.Response(body=data, content_type="application/octet-stream", headers={"X-Deflate": str(int(compressed)), "X-Bed": json.dumps(bed)})


@routes.get("/api/pipeline/{serial}/{item}/gcode")
async def print_gcode(request):
    app: App = request.app[APP]
    item = app.pipeline.find(request.match_info["serial"], request.match_info["item"])
    if item is None:
        raise web.HTTPNotFound()
    return await _gcode(app.pipeline.file(item), item["plate"])


@routes.get("/api/jobs/{id}/image")
async def job_image(request):
    job = request.app[APP].jobs.get(request.match_info["id"])
    if not job or not job.get("output"):
        raise web.HTTPNotFound()
    return _image(await asyncio.to_thread(slicer.plate_image, Path(job["output"]), job["report"]["plates"][0]["plate"]))


@routes.get("/api/jobs/{id}/gcode")
async def job_gcode(request):
    app: App = request.app[APP]
    job = app.jobs.get(request.match_info["id"])
    if not job or not job.get("output"):
        raise web.HTTPNotFound()
    return await _gcode(Path(job["output"]), int(request.query["plate"]))


@routes.get("/api/printers/{serial}/status")
async def printer_status(request):
    app: App = request.app[APP]
    serial = request.match_info["serial"]

    async def read() -> dict:
        status, switches = await asyncio.gather(ha.live_status(serial), app.switches.status(serial))
        return status | switches
    return web.json_response(await app.shared(("status", serial), read))


@routes.get("/api/printers/{serial}/trays")
async def printer_trays(request):
    serial = request.match_info["serial"]
    return web.json_response(await request.app[APP].shared(("trays", serial), lambda: ha.trays(serial)))


@routes.get("/api/printers/{serial}/image")
async def printer_image(request):
    data = await ha.camera_image(request.match_info["serial"], live=request.query.get("live") == "1")
    if data is None:
        raise web.HTTPNotFound()
    return web.Response(body=data, content_type="image/jpeg", headers={"Cache-Control": "no-store"})


@routes.get("/api/printers/{serial}/files")
async def printer_files(request):
    """Stored files: source=printer reads the SD card, otherwise the media cache in Home Assistant."""
    read = ha.printer_files if request.query.get("source") == "printer" else ha.cached_files
    return web.json_response(await asyncio.to_thread(read, request.match_info["serial"]))


@routes.post("/api/printers/{serial}/files/open")
async def open_printer_file(request):
    """Copy a stored 3MF to the models: to print it again or to slice it."""
    body = await request.json()
    name = re.sub(r"(_[0-9a-f]{6})?(\.gcode)?\.3mf$", "", Path(body["path"]).name.removeprefix(f"{body['size']}-"), flags=re.I)
    file_id, directory = _new_upload_dir(request.app[APP])
    path = directory / f"{_safe(name)}.3mf"
    try:
        await asyncio.to_thread(ha.fetch_file, request.match_info["serial"], body["source"], body["path"], int(body["size"]), path)
        info = await asyncio.to_thread(_stored_info, path)
    except BaseException:
        shutil.rmtree(directory, ignore_errors=True)
        raise
    return web.json_response(dict(info, file_id=file_id, file=path.name))


def _stored_info(path: Path) -> dict:
    try:
        return slicer.stored_info(path)
    except files.TooLarge:
        raise
    except Exception as err:
        raise ValueError(f"cannot read {path.name}: {err}")


@routes.get("/api/printers/{serial}/files/download")
async def download_printer_file(request):
    """A stored file or timelapse; from the SD card it is passed on without a copy in Home Assistant."""
    serial, path, size = request.match_info["serial"], request.query["path"], int(request.query["size"])
    local = await asyncio.to_thread(ha.local_copy, serial, request.query["source"], path, size)
    name = Path(path).name.removeprefix(f"{size}-")
    headers = {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}", "Content-Type": "application/octet-stream"}
    if local:
        return web.FileResponse(local, headers=headers)
    chunks = ha.read_file(serial, path)
    response = web.StreamResponse(headers=headers)
    response.content_length = size  # the browser shows the progress and notices an incomplete file
    try:
        data = await asyncio.to_thread(next, chunks, b"")  # errors up to here get a normal answer
        await response.prepare(request)
        try:
            sent = 0
            while data:
                await response.write(data)
                sent += len(data)
                data = await asyncio.to_thread(next, chunks, b"")
            if sent != size:
                raise ha.PrinterError(f"{sent} instead of {size} bytes")
            await response.write_eof()
        except (ha.PrinterError, OSError) as err:  # OSError: canceled in the browser
            log.warning("download of %s stopped: %s", name, err or type(err).__name__)
            if request.transport:
                request.transport.abort()  # an error text would end up in the file
        return response
    finally:
        with contextlib.suppress(ValueError):  # app is stopping during a read: closed when that ends
            await asyncio.to_thread(chunks.close)


@routes.get("/api/printers/{serial}/files/image")
async def printer_file_image(request):
    path = ha.cached_image(request.match_info["serial"], request.query["path"])
    if path is None:
        raise web.HTTPNotFound()
    return web.FileResponse(path)


@routes.post("/api/printers/{serial}/control")
async def printer_control(request):
    try:
        return await _control(request)
    finally:
        request.app[APP].reads.clear()  # the page shows the effect at once


async def _control(request) -> web.Response:
    app: App = request.app[APP]
    serial = request.match_info["serial"]
    body = await request.json() if request.can_read_body else {}
    value = body.get("value")
    if body.get("action") in ("power_on", "power_off"):
        current = app.pipeline.state(serial)["current"]
        await app.switches.power(serial, body["action"] == "power_on", bool(current) and current["state"] == "uploading", body.get("confirmed") is True)
        return web.json_response({"status": "ok"})
    if body.get("action") == "auto_off":
        await app.switches.set_auto_off(ha.printer(serial)["serial"], value is True)
        return web.json_response({"status": "ok"})
    if body.get("action") == "extra_light":
        await app.switches.light(value["entity"], value["on"] is True)
        return web.json_response({"status": "ok"})
    if body.get("action") == "filament" and isinstance(value, dict):
        value["filament"] = app.profiles.filaments().get(value.get("id"))
    await ha.control(serial, body.get("action", ""), value)
    return web.json_response({"status": "ok"})


@routes.post("/api/pipeline/{serial}/release")
async def release(request):
    app: App = request.app[APP]
    body = await request.json() if request.can_read_body else {}
    await app.pipeline.release(request.match_info["serial"], body.get("confirmed") is True)
    return web.json_response({"status": "ok"})


@routes.delete("/api/jobs/{id}")
async def delete_job(request):
    app: App = request.app[APP]
    if request.match_info["id"] not in app.jobs:
        raise web.HTTPNotFound()
    app.delete_jobs([request.match_info["id"]])
    return web.json_response({"status": "ok"})


@routes.delete("/api/jobs")
async def delete_finished_jobs(request):
    app: App = request.app[APP]
    app.delete_jobs([j["id"] for j in app.jobs.values() if j["state"] in ("done", "error")])
    return web.json_response({"status": "ok"})


@routes.delete("/api/pipeline/{serial}")
async def clear_pipeline(request):
    await request.app[APP].pipeline.clear(request.match_info["serial"])
    return web.json_response({"status": "ok"})


@routes.delete("/api/pipeline/{serial}/{item}")
async def remove_print(request):
    app: App = request.app[APP]
    await app.pipeline.remove(request.match_info["serial"], request.match_info["item"])
    return web.json_response({"status": "ok"})


@routes.get("/api/log")
async def app_log(request):
    if "download" in request.query:
        return web.Response(text=applog.text(LOG_FILE), headers={"Content-Disposition": 'attachment; filename="bamflow.log"'})
    return web.json_response({"entries": applog.entries(LOG_FILE, 1000), "slicer": applog.slicer_logs(DATA / "jobs")})


@routes.get("/api/log/slicer/{id:[0-9a-f]{32}}")
async def slicer_log(request):
    path = DATA / "jobs" / request.match_info["id"] / "slicer.log"
    if not path.exists():
        raise web.HTTPNotFound()
    headers = {"Content-Disposition": 'attachment; filename="slicer.log"'} if "download" in request.query else {}
    return web.Response(text=applog.slicer_text(path), headers=headers)


@routes.get("/api/jobs/{id}/download")
async def download(request):
    app: App = request.app[APP]
    job = app.jobs.get(request.match_info["id"])
    if not job or not job.get("output"):
        raise web.HTTPNotFound()
    name = f"{Path(job['file']).stem}.gcode.3mf"
    return web.FileResponse(job["output"], headers={"Content-Disposition": f'attachment; filename="{name}"'})


async def start_background(webapp: web.Application) -> None:
    app: App = webapp[APP]
    tasks = [asyncio.create_task(app.worker()), asyncio.create_task(app.pipeline.run()),
             asyncio.create_task(app.check_slicer())]
    if app.install_card:
        tasks.append(asyncio.create_task(card.run()))
    if os.environ.get("SUPERVISOR_TOKEN"):
        tasks.append(asyncio.create_task(app.notifier.run()))
        tasks.append(asyncio.create_task(app.switches.run_auto_off(lambda serial: app.pipeline.state(serial)["current"] is not None)))
        tasks.append(asyncio.create_task(app.ha_entities()))
    webapp[TASKS] = tasks


def create_app() -> web.Application:
    webapp = web.Application(middlewares=[guard], client_max_size=4 * files.MB)  # JSON; uploads are read in pieces
    DATA.mkdir(parents=True, exist_ok=True)
    applog.setup(LOG_FILE)
    log.info("BamFlow %s started", VERSION)
    webapp[APP] = App()
    webapp.add_routes(routes)
    webapp.router.add_static("/static", WEB)
    if THREE.is_dir():
        webapp.router.add_static("/three", THREE)
    webapp.on_startup.append(start_background)
    return webapp


if __name__ == "__main__":
    web.run_app(create_app(), port=8099, access_log=None)
