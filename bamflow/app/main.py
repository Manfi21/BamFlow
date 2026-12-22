"""BamFlow app: ingress web UI + API, slice job queue, HA entities."""

import asyncio
import json
import os
import re
import shutil
import time
import uuid
from pathlib import Path

from aiohttp import web

from . import ha, mesh, slicer
from .cloud import BambuCloud, CloudError, spool_warnings
from .mqtt import Entities
from .pipeline import Pipeline
from .profiles import CLOUD_TYPES, Profiles

DATA = Path(os.environ.get("BAMBU_DATA", "/data"))
PROFILES_DIR = Path(os.environ.get("BAMBU_PROFILES", "/opt/bambustudio/resources/profiles"))
WEB = Path(__file__).parent / "web"
THREE = Path(os.environ.get("THREE_DIR", "/opt/three"))  # three.js for the 3D preview
VERSION = os.environ.get("BUILD_VERSION", "dev")
INGRESS_IP = "172.30.32.2"
KEEP_JOBS = 10
KEEP_UPLOADS = 20
MAX_COPIES = 500
CLOUD = "cloud:"  # preset reference prefix for synced presets; system presets are referenced by name
BED_TYPES = ["Cool Plate", "Engineering Plate", "High Temp Plate", "Textured PEI Plate", "Supertack Plate"]


class App:
    def __init__(self):
        for d in ("uploads", "jobs"):
            (DATA / d).mkdir(parents=True, exist_ok=True)
        self.profiles = Profiles(PROFILES_DIR)
        self.cloud = BambuCloud(DATA / "cloud.json")
        self.settings = _read_json(DATA / "settings.json")
        self.jobs: dict[str, dict] = {}
        self.queue: asyncio.Queue = asyncio.Queue()
        self.cloud_cache: tuple[float, dict] = (0.0, {})
        self.pipeline = Pipeline(DATA / "pipeline", self.on_pipeline)
        self.entities = Entities(VERSION, self.on_select, self.print_last, self.pipeline.release)

    # --- presets -----------------------------------------------------------------------------------------------

    async def cloud_presets(self) -> dict[str, list[dict]]:
        if not self.cloud.logged_in:
            return {}
        stamp, cached = self.cloud_cache
        if time.monotonic() - stamp > 300:
            try:
                cached = await self.cloud.presets()
            except CloudError as err:
                print(f"cloud presets: {err}", flush=True)
            self.cloud_cache = (time.monotonic(), cached)
        return cached

    async def preset_refs(self, ptype: str, machine: str | None) -> list[str]:
        system_machine = await self.system_name("machine", machine) if machine else None
        refs = self.profiles.names(ptype, system_machine)
        group = next(g for g, t in CLOUD_TYPES.items() if t == ptype)
        cloud = [CLOUD + p["name"] for p in (await self.cloud_presets()).get(group, [])]
        return cloud + refs

    async def load_preset(self, ptype: str, ref: str) -> tuple[dict, dict]:
        """Raw preset data and its user-preset parents."""
        if not ref.startswith(CLOUD):
            return self.profiles.raw(ptype, ref), {}
        group = next(g for g, t in CLOUD_TYPES.items() if t == ptype)
        name = ref[len(CLOUD):]
        entry = next((p for p in (await self.cloud_presets()).get(group, []) if p["name"] == name), None)
        if entry is None:
            raise CloudError(f"synced {ptype} preset not found: {name}")
        return await self.cloud.preset_chain(entry["setting_id"], group)

    async def system_name(self, ptype: str, ref: str) -> str:
        if not ref.startswith(CLOUD):
            return ref
        data, user = await self.load_preset(ptype, ref)
        return self.profiles.system_parent(data, user)

    async def write_preset(self, ptype: str, ref: str, path: Path) -> Path:
        data, user = await self.load_preset(ptype, ref)
        path.write_text(json.dumps(self.profiles.full_config(ptype, data, user), indent=1))
        return path

    # --- jobs --------------------------------------------------------------------------------------------------

    async def update(self, job: dict, state: str, progress: int, message: str) -> None:
        job.update(state=state, progress=progress, message=message)
        print(f"job {job['id']}: {state} {message}", flush=True)
        await self.entities.publish_job(job)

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
            except Exception as err:  # every failure ends the job visibly
                await self.update(job, "error", job["progress"], str(err))
            finally:
                self.queue.task_done()

    async def slice(self, job: dict) -> None:
        await self.update(job, "slicing", 10, "preparing presets")
        src = Path(job["source"])
        out = DATA / "jobs" / job["id"]
        out.mkdir(parents=True, exist_ok=True)
        info = slicer.project_info(src)
        notes = []
        machine_sys = await self.system_name("machine", job["machine"])
        settings = [await self.write_preset("machine", job["machine"], out / "machine.json")]

        process = job.get("process")
        embedded = info.get("process") if info["kind"] == "3mf" else None
        if not process and embedded and not self.profiles.compatible("process", embedded, machine_sys):
            # 3MF made for another printer: same process for the target, as the GUI does. A compatible
            # embedded process is kept, including the project's own changes (e.g. MakerWorld profiles).
            process = self.profiles.equivalent("process", embedded, machine_sys)
            if process:
                notes.append(f"process {embedded} -> {process}")
        if not process and info["kind"] == "stl":
            raise ValueError("STL needs a process preset")
        if process:
            settings.append(await self.write_preset("process", process, out / "process.json"))

        filaments: list[Path | None] = []
        refs = job.get("filaments") or []
        if info["kind"] == "stl":
            if not refs or not refs[0]:
                raise ValueError("STL needs a filament preset")
            filaments.append(await self.write_preset("filament", refs[0], out / "filament_1.json"))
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
        await self.update(job, "slicing", 30, message)
        plates = []
        if copies > 1:
            expected, copies_src = copies, src
            if not stl:
                copies_src = out / "copies.3mf"
                expected = slicer.multiply_3mf(src, copies_src, job["plate"], copies)
            # Copies may need several plates (0 = all).
            cmd = slicer.build_command(copies_src, out, 0, settings, filaments, bed_type, True, copies if stl else 1)
            try:
                output = await slicer.run(cmd, out)
                plates = slicer.slice_reports(output)
            except slicer.SliceError as err:
                print(f"job {job['id']}: copies not arranged: {err}", flush=True)
            # The slicer drops objects it cannot arrange without an error.
            if sum(p["objects"] for p in plates) != expected:
                plates = []
                await self.update(job, "slicing", 50, "copies cannot be arranged, one print per copy")
        if not plates:
            cmd = slicer.build_command(src, out, job["plate"], settings, filaments, bed_type, stl)
            output = await slicer.run(cmd, out)
            plates = [slicer.slice_report(output, job["plate"])] * copies
        slicer.set_printer_model_id(output, self.profiles.machine_model(machine_sys).get("model_id", ""))
        job["output"] = str(output)
        job["report"] = {
            "prediction_s": sum(p["prediction_s"] for p in plates),
            "weight_g": round(sum(p["weight_g"] for p in plates), 2),
            "plates": plates,
        }
        report = dict(job["report"], file=job["file"])
        await self.entities.publish_report(report)
        # Own copy: job directories are pruned, "Print last job" must keep working.
        shutil.copyfile(output, DATA / "last_job.gcode.3mf")
        _write_json(DATA / "last_job.json", dict(job, output=str(DATA / "last_job.gcode.3mf")))
        await self.update(job, "sliced", 70, "sliced")

    async def enqueue(self, job: dict) -> None:
        """Every plate becomes one print of the printer's pipeline."""
        serial = job["printer"]
        name = ha.printer(serial)["name"]
        items = []
        for p in job["report"]["plates"]:
            use_ams, ams_mapping = ha.ams_arguments(job["mapping"], [f["id"] for f in p["filaments"]])
            items.append({"name": _safe(Path(job["file"]).stem), "plate": p["plate"], "objects": p["objects"],
                          "prediction_s": p["prediction_s"], "weight_g": p["weight_g"], "use_ams": use_ams,
                          "ams_mapping": ams_mapping, "options": job["options"]})
        was_empty = self.pipeline.state(serial)["state"] == "empty"
        source = Path(job["source"])  # uploads are pruned
        image = slicer.plate_image(source, job["plate"]) if source.exists() else None
        await self.pipeline.add(serial, Path(job["output"]), items, image)
        message = f"{len(items)} plate(s) added to the pipeline of {name}"
        if job["print"] == "now":
            try:
                if not was_empty:
                    raise ha.PrinterError("other prints are waiting")
                await self.pipeline.release(serial)
                message += ", first print starting"
            except ha.PrinterError as err:
                message += f", not started: {err}"
        job["warnings"] = await self.check_spools(job)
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
        await self.entities.publish_pipeline(serial, self.pipeline.state(serial))

    def add_job(self, job: dict) -> dict:
        job.update(id=uuid.uuid4().hex, state="queued", progress=0, message="queued", created=time.time())
        self.jobs[job["id"]] = job
        for old in sorted(self.jobs.values(), key=lambda j: j["created"])[:-KEEP_JOBS]:
            if old["state"] in ("done", "error"):
                self.jobs.pop(old["id"])
                shutil.rmtree(DATA / "jobs" / old["id"], ignore_errors=True)
        self.queue.put_nowait(job)
        return job

    async def print_last(self) -> None:
        last = _read_json(DATA / "last_job.json")
        if not last.get("output") or not Path(last["output"]).exists():
            print("print last job: no sliced job available", flush=True)
            return
        last = {k: v for k, v in last.items() if k not in ("id", "state", "progress", "message")}
        self.add_job(dict(last, print="now"))

    # --- defaults / selects ------------------------------------------------------------------------------------

    async def on_select(self, key: str, value: str) -> None:
        if key == "printer":
            value = next((p["serial"] for p in ha.printers() if p["name"] == value), "")
        self.settings[key] = value
        _write_json(DATA / "settings.json", self.settings)
        await self.publish_selects()

    async def publish_selects(self) -> None:
        printers = ha.printers()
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
    return json.loads(path.read_text()) if path.exists() else {}


def _write_json(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, indent=1))


def _prune(directory: Path, keep: int) -> None:
    entries = sorted(directory.iterdir(), key=lambda p: p.stat().st_mtime)
    for old in entries[:-keep]:
        shutil.rmtree(old, ignore_errors=True)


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
        return web.json_response({"error": str(err)}, status=400)


@routes.get("/")
async def index(request):
    return web.FileResponse(WEB / "index.html")


@routes.get("/api/meta")
async def meta(request):
    app: App = request.app[APP]
    return web.json_response({
        "version": VERSION,
        "printers": [{k: p[k] for k in ("serial", "name", "device_type")} for p in ha.printers()],
        "settings": app.settings,
        "cloud": {"logged_in": app.cloud.logged_in, "email": app.cloud.state.get("email", ""),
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


def _new_upload_dir() -> tuple[str, Path]:
    _prune(DATA / "uploads", KEEP_UPLOADS)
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
    file_id, directory = _new_upload_dir()
    with (directory / name).open("wb") as f:
        while chunk := await field.read_chunk(1 << 20):
            f.write(chunk)
    return web.json_response(_file_info(file_id, directory / name))


@routes.post("/api/makerworld")
async def makerworld(request):
    app: App = request.app[APP]
    if not app.cloud.logged_in:
        raise CloudError("MakerWorld download needs a Bambu account login")
    file_id, directory = _new_upload_dir()
    path = await app.cloud.makerworld_download((await request.json())["url"], directory)
    return web.json_response(_file_info(file_id, path))


@routes.get("/api/makerworld/search")
async def makerworld_search(request):
    app: App = request.app[APP]
    return web.json_response(await app.cloud.makerworld_search(request.query["q"], int(request.query.get("offset", 0))))


@routes.get("/api/makerworld/favorites")
async def makerworld_favorites(request):
    app: App = request.app[APP]
    return web.json_response(await app.cloud.makerworld_favorites(int(request.query.get("offset", 0))))


@routes.get("/api/filaments")
async def filaments(request):
    app: App = request.app[APP]
    return web.json_response(await app.cloud.filaments())


@routes.get("/api/makerworld/design/{id}")
async def makerworld_profiles(request):
    app: App = request.app[APP]
    return web.json_response(await app.cloud.makerworld_profiles(int(request.match_info["id"])))


def _file_info(file_id: str, path: Path) -> dict:
    try:
        info = slicer.project_info(path)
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
    return _image(slicer.plate_image(path, int(request.query.get("plate", 1))))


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
    info = slicer.project_info(_upload_path(q["file_id"]))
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
    job = app.add_job({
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
    return web.json_response([dict(app.pipeline.state(p["serial"]), serial=p["serial"], name=p["name"])
                              for p in ha.printers()])


@routes.get("/api/pipeline/{serial}/{item}/image")
async def print_image(request):
    app: App = request.app[APP]
    state = app.pipeline.state(request.match_info["serial"])
    ids = [i["id"] for i in state["items"] + [state["current"]] if i]
    path = app.pipeline.image(request.match_info["item"])
    return _image(path.read_bytes() if request.match_info["item"] in ids and path.exists() else None)


@routes.get("/api/printers/{serial}/status")
async def printer_status(request):
    return web.json_response(await ha.live_status(request.match_info["serial"]))


@routes.post("/api/pipeline/{serial}/release")
async def release(request):
    app: App = request.app[APP]
    await app.pipeline.release(request.match_info["serial"])
    return web.json_response({"status": "ok"})


@routes.delete("/api/pipeline/{serial}/{item}")
async def remove_print(request):
    app: App = request.app[APP]
    await app.pipeline.remove(request.match_info["serial"], request.match_info["item"])
    return web.json_response({"status": "ok"})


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
    tasks = [asyncio.create_task(app.worker()), asyncio.create_task(app.pipeline.run())]
    if os.environ.get("SUPERVISOR_TOKEN"):
        try:
            credentials = await ha.mqtt_credentials()
            await app.entities.setup()
            await app.publish_selects()
            for p in ha.printers():
                await app.entities.setup_pipeline(p["serial"], p["name"])
                await app.on_pipeline(p["serial"])
            tasks.append(asyncio.create_task(app.entities.run(credentials)))
        except Exception as err:
            print(f"HA entities disabled: {err}", flush=True)
    webapp[TASKS] = tasks


def create_app() -> web.Application:
    webapp = web.Application(middlewares=[guard], client_max_size=512 * 1024 * 1024)
    webapp[APP] = App()
    webapp.add_routes(routes)
    webapp.router.add_static("/static", WEB)
    if THREE.is_dir():
        webapp.router.add_static("/three", THREE)
    webapp.on_startup.append(start_background)
    return webapp


if __name__ == "__main__":
    web.run_app(create_app(), port=8099)
