"""End-to-end: web API -> slice -> ha-bambulab cache upload -> print_project_file, against a fake Supervisor/HA.

Needs the BambuStudio CLI with generated *_full presets (container or BAMBU_STUDIO/BAMBU_PROFILES env).
"""

import asyncio
import json
import re
import struct
import os
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path
from unittest import mock

from aiohttp import ClientSession, FormData, WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer

from app import card, ha, remote, slicer
from app.notify import Notifier
from tests.test_app import PROFILES, cube_stl

SERIAL = "01P00A000000001"


def fake_storage(path: Path) -> None:
    entries = [{"entry_id": "e1", "domain": "bambu_lab", "title": "P1S", "data": {"serial": SERIAL, "device_type": "P1S"},
                "options": {"host": "192.0.2.10", "access_code": "12345678", "name": "Workshop P1S"}}]
    devices = [
        {"id": "dev1", "identifiers": [["bambu_lab", SERIAL]], "name": f"P1S_{SERIAL}", "via_device_id": None},
        {"id": "dev2", "identifiers": [["bambu_lab", "AMS1"]], "name": f"P1S_{SERIAL}_AMS_1", "via_device_id": "dev1"},
    ]
    entities = [
        {"entity_id": f"sensor.ams_tray_{n}", "unique_id": f"P1S_{SERIAL}_AMS_AMS1_tray_{n}", "platform": "bambu_lab",
         "device_id": "dev2"} for n in (1, 2)
    ] + [{"entity_id": f"sensor.{key}", "unique_id": f"{SERIAL}_{key}", "platform": "bambu_lab", "device_id": "dev1"}
         for key in ("print_status", "print_progress", "remaining_time", "current_layer", "total_layers", "nozzle_temp",
                     "target_nozzle_temp", "bed_temp", "subtask_name", "mqtt_encryption", "developer_lan_mode")]
    entities += [{"entity_id": e, "unique_id": f"{SERIAL}_{key}", "platform": "bambu_lab", "device_id": "dev1"}
                 for e, key in (("camera.p1s", "camera"), ("switch.p1s_camera", "camera"), ("image.p1s", "cover_image"))]
    for name, data in (("core.config_entries", {"entries": entries}), ("core.device_registry", {"devices": devices}),
                       ("core.entity_registry", {"entities": entities}), ("core.config", {"language": "de"})):
        (path / name).write_text(json.dumps({"data": data}))


class FakeSupervisor:
    def __init__(self, cache_root: Path):
        self.cache_root = cache_root
        self.prints = []
        self.websockets = []
        self.resources = []
        self.notifications = []
        self.notifier = None
        self.camera = b"jpeg 1"
        self.status = "idle"
        self.sensors = {"nozzle_temp": "25", "target_nozzle_temp": "0", "bed_temp": "24"}
        # Test data for HA API endpoints
        self.entries = [{"entry_id": "e1", "domain": "bambu_lab", "title": "P1S", "data": {"serial": SERIAL, "device_type": "P1S"},
                        "options": {"host": "192.0.2.10", "access_code": "12345678", "name": "Workshop P1S"}, "disabled_by": None}]
        self.devices = [
            {"id": "dev1", "identifiers": [["bambu_lab", SERIAL]], "name": f"P1S_{SERIAL}", "via_device_id": None, "name_by_user": None},
            {"id": "dev2", "identifiers": [["bambu_lab", "AMS1"]], "name": f"P1S_{SERIAL}_AMS_1", "via_device_id": "dev1", "name_by_user": None},
        ]
        self.entities = [
            {"entity_id": f"sensor.ams_tray_{n}", "unique_id": f"P1S_{SERIAL}_AMS_AMS1_tray_{n}", "platform": "bambu_lab",
             "device_id": "dev2", "disabled_by": None} for n in (1, 2)
        ] + [{"entity_id": f"sensor.{key}", "unique_id": f"{SERIAL}_{key}", "platform": "bambu_lab", "device_id": "dev1", "disabled_by": None}
             for key in ("print_status", "print_progress", "remaining_time", "current_layer", "total_layers", "nozzle_temp",
                         "target_nozzle_temp", "bed_temp", "subtask_name", "mqtt_encryption", "developer_lan_mode")]
        self.entities += [{"entity_id": e, "unique_id": f"{SERIAL}_{key}", "platform": "bambu_lab", "device_id": "dev1", "disabled_by": None}
                          for e, key in (("camera.p1s", "camera"), ("switch.p1s_camera", "camera"), ("image.p1s", "cover_image"))]
        self.app = web.Application()
        self.app.add_routes([
            web.get("/core/api/states/{entity}", self.state),
            web.get("/core/api/camera_proxy/camera.p1s", self.snapshot),
            web.get("/core/websocket", self.websocket),
            web.post("/core/api/bambu_lab/ensure_cache_file", self.ensure),
            web.post("/core/api/services/bambu_lab/print_project_file", self.print_file),
            web.post("/core/api/services/notify/mobile_app_test", self.notify),
            # New HA API endpoints
            web.get("/core/api/config/config_entries/entry", self.config_entries),
            web.get("/core/api/config/device_registry/list", self.device_registry),
            web.get("/core/api/config/entity_registry/list", self.entity_registry),
        ])

    async def snapshot(self, request):
        return web.Response(body=self.camera, status=200 if self.camera else 500)

    async def state(self, request):
        if request.match_info["entity"] in ("camera.p1s", "image.p1s"):
            return web.json_response({"entity_id": request.match_info["entity"], "state": "idle"
                                      if request.match_info["entity"] == "camera.p1s" else "2026-12-23T10:00:00"})
        if request.match_info["entity"] == "sensor.print_status":
            return web.json_response({"state": self.status})
        key = request.match_info["entity"].removeprefix("sensor.")
        if not key.startswith("ams_"):
            unit = {"unit_of_measurement": "h"} if key == "remaining_time" else {}
            return web.json_response({"state": self.sensors.get(key, "unknown"), "attributes": unit})
        tray = {"sensor.ams_tray_1": ("PETG", "#FFFFFFFF"), "sensor.ams_tray_2": ("PLA", "#00AE42FF")}
        t, c = tray[request.match_info["entity"]]
        return web.json_response({"attributes": {"type": t, "filament_id": "GFA00", "color": c, "name": f"Bambu {t}", "empty": False}})

    async def ensure(self, request):
        body = await request.json()
        local = self.cache_root / body["cache_path"]
        for ws in self.websockets:
            for name, sent in (("other", 9), (local.name, 5), (local.name, 10)):
                await ws.send_json({"id": 1, "type": "event", "event": {"data": {"filename": name, "bytes_sent": sent, "total": 10}}})
        await asyncio.sleep(0.05)
        ok = local.is_file() and local.stat().st_size == body["expected_size"]
        return web.json_response({"status": "uploaded" if ok else "error"})

    async def websocket(self, request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_json({"type": "auth_required"})
        await ws.receive_json()
        await ws.send_json({"type": "auth_ok"})
        command = await ws.receive_json()
        while command["type"].startswith("lovelace/resources/"):
            fields = {k: v for k, v in command.items() if k not in ("id", "type", "resource_id")}
            if command["type"].endswith("/create"):
                self.resources.append({"id": "r1", **fields})
            elif command["type"].endswith("/update"):
                next(r for r in self.resources if r["id"] == command["resource_id"]).update(fields)
            await ws.send_json({"id": command["id"], "type": "result", "success": True, "result": self.resources})
            message = await ws.receive()
            if message.type != WSMsgType.TEXT:
                return ws
            command = message.json()
        if command.get("event_type") == "bambu_lab_event":
            self.subscriptions = [command, await ws.receive_json(), await ws.receive_json()]
            self.notifier = ws
            async for _ in ws:
                pass
            return ws
        assert command["event_type"] == "bambu_upload_progress"
        self.websockets.append(ws)
        async for _ in ws:
            pass
        self.websockets.remove(ws)
        return ws

    async def notify(self, request):
        self.notifications.append(await request.json())
        return web.json_response([])

    async def print_file(self, request):
        self.prints.append(await request.json())
        return web.json_response([])

    # New HA API endpoints
    async def config_entries(self, request):
        return web.json_response({"data": {"entries": self.entries}})

    async def device_registry(self, request):
        return web.json_response({"data": {"devices": self.devices}})

    async def entity_registry(self, request):
        return web.json_response({"data": {"entities": self.entities}})


@unittest.skipUnless(Path(slicer.BAMBU_STUDIO).exists() and (PROFILES / "BBL" / "machine_full").is_dir(),
                     "BambuStudio CLI with generated *_full presets not available")
class EndToEndTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        for d in ("storage", "media/ha-bambulab", "data"):
            (root / d).mkdir(parents=True)
        fake_storage(root / "storage")
        ha.STORAGE, ha.CACHE_ROOT = root / "storage", root / "media/ha-bambulab"
        self.supervisor = FakeSupervisor(ha.CACHE_ROOT)
        self.sv_server = TestServer(self.supervisor.app)
        await self.sv_server.start_server()
        os.environ.update(BAMBU_DATA=str(root / "data"), BAMBU_PROFILES=str(PROFILES),
                          HA_SUPERVISOR=str(self.sv_server.make_url("")).rstrip("/"))
        import importlib

        from app import main
        importlib.reload(main)  # DATA from env
        ha.CACHE_ROOT = root / "media/ha-bambulab"  # restore after reload
        self.main = main
        self.webapp = main.create_app()
        self.pipeline = self.webapp[main.APP].pipeline
        self.client = TestClient(TestServer(self.webapp))
        await self.client.start_server()
        self.root = root

    async def asyncTearDown(self):
        await self.client.close()
        await self.sv_server.close()
        self.tmp.cleanup()

    async def upload(self, name: str, data: bytes) -> dict:
        form = FormData()
        form.add_field("file", data, filename=name)
        r = await self.client.post("/api/upload", data=form)
        self.assertEqual(r.status, 200, await r.text())
        return await r.json()

    async def run_job(self, body: dict) -> dict:
        r = await self.client.post("/api/jobs", json=body)
        self.assertEqual(r.status, 200, await r.text())
        job_id = (await r.json())["id"]
        for _ in range(600):
            jobs = await (await self.client.get("/api/jobs")).json()
            job = next(j for j in jobs if j["id"] == job_id)
            if job["state"] in ("done", "error"):
                return job
            await asyncio.sleep(0.2)
        self.fail("job timeout")

    async def queue(self) -> dict:
        return (await (await self.client.get("/api/pipeline")).json())[0]

    async def release(self) -> tuple[int, dict]:
        r = await self.client.post(f"/api/pipeline/{SERIAL}/release", json={})
        body = await r.json()
        await asyncio.gather(*self.pipeline.tasks)
        return r.status, body

    async def printer_state(self, status: str) -> dict:
        self.supervisor.status = status
        await self.pipeline.poll()
        return await self.queue()

    async def test_copies_run_through_pipeline(self):
        info = await self.upload("cube.stl", cube_stl(40).encode())
        job = await self.run_job({"file_id": info["file_id"], "printer": SERIAL, "machine": "Bambu Lab P1S 0.4 nozzle",
                                  "process": "0.20mm Standard @BBL X1C", "copies": 50, "print": "queue", "mapping": [1],
                                  "filaments": ["Bambu PLA Basic @BBL P1S 0.4 nozzle"]})
        self.assertEqual(job["state"], "done", job["message"])
        q = await self.queue()
        self.assertEqual((q["state"], sum(i["objects"] for i in q["items"])), ("waiting", 50))
        self.assertEqual([i["plate"] for i in q["items"]], [1, 2])
        self.assertEqual(self.supervisor.prints, [])  # nothing starts without a release
        for url in (f"/api/jobs/{job['id']}/gcode?plate=2", f"/api/pipeline/{SERIAL}/{q['items'][1]['id']}/gcode"):
            r = await self.client.get(url)
            data = await r.read()
            gcode = zlib.decompress(data, -15) if r.headers["X-Deflate"] == "1" else data
            self.assertEqual(gcode, zipfile.ZipFile(job["output"]).read("Metadata/plate_2.gcode"))

        self.supervisor.status = "running"  # printer busy with another print
        self.assertEqual((await self.release())[0], 400)
        self.supervisor.status = "finish"
        self.assertEqual((await self.release())[0], 200)
        self.assertEqual((await self.release())[0], 400)  # no double start
        self.assertEqual([p["plate"] for p in self.supervisor.prints], [1])
        # "finish" of the previous print must not end the new one
        self.assertEqual((await self.printer_state("finish"))["state"], "printing")
        await self.printer_state("prepare")
        await self.printer_state("offline")
        self.assertEqual((await self.printer_state("running"))["state"], "printing")
        self.assertEqual((await self.printer_state("finish"))["state"], "waiting")
        self.assertEqual(len(self.supervisor.prints), 1)

        await self.release()
        await self.printer_state("running")
        q = await self.printer_state("failed")
        self.assertEqual((q["state"], len(q["items"])), ("halted", 1))
        self.assertEqual((await self.release())[0], 200)  # resume repeats the print
        self.assertEqual([p["plate"] for p in self.supervisor.prints], [1, 2, 2])
        await self.printer_state("running")
        self.assertEqual((await self.printer_state("finish"))["state"], "empty")
        self.assertEqual([p.name for p in self.pipeline.dir.iterdir()], ["pipeline.json"])

    async def slice_with(self, info: dict, changes: dict) -> tuple[dict, str]:
        """Job and G-code of a cube sliced with changed settings."""
        body = {"file_id": info["file_id"], "machine": "Bambu Lab P1S 0.4 nozzle", "tweaks": changes}
        if info["kind"] == "stl":
            body |= {"process": "0.20mm Standard @BBL X1C", "filaments": ["Bambu PLA Basic @BBL P1S 0.4 nozzle"]}
        job = await self.run_job(body)
        self.assertEqual(job["state"], "done", job["message"])
        return job, zipfile.ZipFile(job["output"]).read("Metadata/plate_1.gcode").decode()

    async def test_changed_settings_reach_the_gcode(self):
        info = await self.upload("cube.stl", cube_stl(20).encode())
        r = await self.client.get("/api/tweaks", params={"file_id": info["file_id"], "machine": "Bambu Lab P1S 0.4 nozzle",
                                                         "process": "0.20mm Standard @BBL X1C"})
        spec = await r.json()
        self.assertEqual([spec[k]["value"] for k in ("wall_loops", "sparse_infill_density", "brim_type")], ["2", "15", "auto_brim"])
        self.assertEqual(spec["layer_height"]["rule"], [0.08, 0.28, 0.01])
        changes = {"enable_support": "1", "support_type": "normal(auto)", "support_threshold_angle": "45",
                   "support_on_build_plate_only": "1", "wall_loops": "4", "sparse_infill_density": "30",
                   "sparse_infill_pattern": "gyroid", "layer_height": "0.16", "top_shell_layers": "7", "bottom_shell_layers": "6",
                   "brim_type": "outer_only", "brim_width": "8", "raft_layers": "2", "seam_position": "back",
                   "ironing_type": "top", "fuzzy_skin": "external", "print_sequence": "by object"}
        _, gcode = await self.slice_with(info, changes)
        for key, value in (changes | {"sparse_infill_density": "30%"}).items():
            self.assertIn(f"\n; {key} = {value}\n", gcode)
        self.assertIn("; FEATURE: Ironing", gcode)

        _, gcode = await self.slice_with(info, {"sparse_infill_density": "100", "brim_type": "outer_only"})
        self.assertIn("; FEATURE: Brim", gcode)
        self.assertIn("\n; sparse_infill_pattern = zig-zag\n", gcode)
        _, gcode = await self.slice_with(info, {"spiral_mode": "1", "wall_loops": "5"})
        self.assertIn("\n; spiral_mode = 1\n", gcode)
        self.assertNotIn("; FEATURE: Sparse infill", gcode)

        for bad in ({"wall_loops": "0"}, {"layer_height": "0.5"}, {"seam_position": "x"}, {"start_gcode": "G28"},
                    {"wall_loops": "2;3"}):
            r = await self.client.post("/api/jobs", json={"file_id": info["file_id"], "machine": "Bambu Lab P1S 0.4 nozzle",
                                                          "tweaks": bad})
            self.assertEqual(r.status, 400, bad)

    async def test_changed_settings_replace_values_of_parts(self):
        stl = await self.upload("cube.stl", cube_stl(20).encode())
        job, _ = await self.slice_with(stl, {})
        project = self.root / "parts.3mf"  # sliced project with own values of the object
        with zipfile.ZipFile(job["output"]) as z, zipfile.ZipFile(project, "w") as out:
            for name in z.namelist():
                data = z.read(name)
                if name == "Metadata/model_settings.config":
                    own = b'<metadata key="wall_loops" value="6"/><metadata key="top_shell_layers" value="1"/>'
                    data = re.sub(rb'(<object id="\d+">)', rb"\1" + own, data)
                    self.assertIn(own, data)
                if not name.endswith(".gcode"):
                    out.writestr(name, data)
        info = await self.upload("parts.3mf", project.read_bytes())
        weight = {}
        for loops in (None, "2"):
            job, _ = await self.slice_with(info, {"wall_loops": loops} if loops else {})
            weight[loops] = job["report"]["weight_g"]
            config = zipfile.ZipFile(job["output"]).read("Metadata/model_settings.config").decode()
            self.assertEqual('key="wall_loops"' in config, loops is None)
            self.assertIn('key="top_shell_layers" value="1"', config)  # not changed, kept
        self.assertGreater(weight[None], weight["2"] * 1.05)

    async def test_slicer_warning_and_error_reason(self):
        def box(x: int, y: int, z: int, z0: int) -> str:
            def scale(m: re.Match) -> str:
                a, b, c = (float(v) for v in m[1].split())
                return f"vertex {a * x} {b * y} {c * z + z0}"
            return re.sub(r"vertex (.*)", scale, cube_stl(1))
        body = {"machine": "Bambu Lab P1S 0.4 nozzle", "process": "0.20mm Standard @BBL X1C",
                "filaments": ["Bambu PLA Basic @BBL P1S 0.4 nozzle"]}
        info = await self.upload("overhang.stl", (box(20, 20, 20, 0) + box(60, 20, 5, 20)).encode())
        job = await self.run_job(body | {"file_id": info["file_id"], "printer": SERIAL, "print": "queue", "mapping": [1]})
        self.assertEqual(job["state"], "done", job["message"])
        self.assertIn("floating cantilever", job["warnings"][0])
        info = await self.upload("gap.stl", (box(20, 20, 5, 0) + box(20, 20, 5, 20)).encode())
        job = await self.run_job(body | {"file_id": info["file_id"]})
        self.assertEqual((job["state"], job["message"]), ("error", "Object can't be printed for empty layer between 5 and 20.2."))

    async def test_progress_of_slicing_and_upload(self):
        info = await self.upload("cube.stl", cube_stl(60).encode())
        app, seen = self.webapp[self.main.APP], []
        original = app.slicing_progress

        def progress(job: dict):
            report = original(job)

            def record(percent: int, step: str) -> None:
                report(percent, step)
                seen.append((job["progress"], step))
            return record
        app.slicing_progress = progress
        await self.slice_with(info, {})
        self.assertIn("Slicing finished", [step for _, step in seen])  # short steps can be skipped under load
        self.assertEqual([p for p, _ in seen], sorted(p for p, _ in seen))
        self.assertGreater(len({p for p, _ in seen}), 5)

        percent = []
        file = self.root / "x.gcode.3mf"
        file.write_bytes(b"x" * 10)
        watch = asyncio.create_task(ha._watch_upload(file.name, percent.append))
        while not self.supervisor.websockets:
            await asyncio.sleep(0.01)
        self.assertEqual(await ha.upload(ha.printer(SERIAL), file, file.name, lambda p: None), "ha-bambulab")
        watch.cancel()
        self.assertEqual(percent, [50, 100])

    async def test_makerworld_download_and_profiles(self):
        design = {"designCreator": {"uid": 7}, "defaultInstanceId": 2, "title": "Cube", "instances": [
            {"id": 1, "profileId": 11, "instanceCreator": {"uid": 8, "name": "b"}, "printCount": 5},
            {"id": 2, "profileId": 12, "instanceCreator": {"uid": 7, "name": "a"}, "printCount": 9, "ratingCount": 2,
             "ratingScoreTotal": 9}]}
        body = b"z" * 1_000_000

        async def download(request):
            return web.Response(body=body if request.match_info["id"] == "2" else b"", status=200 if request.match_info["id"] == "2" else 403,
                                content_type="application/octet-stream")
        cloud_app = web.Application()
        cloud_app.add_routes([web.get("/v1/design-service/design/5", lambda r: web.json_response(design)),
                              web.get("/v1/design-service/instance/{id}/f3mf", download)])
        async with TestServer(cloud_app) as server:
            cloud = self.webapp[self.main.APP].cloud
            cloud.state = {"token": "t", "region": "global", "email": "e"}
            cloud._api = lambda region=None: str(server.make_url("")).rstrip("/")
            profiles = await (await self.client.get("/api/makerworld/design/5")).json()
            self.assertEqual([(p["profile_id"], p["by_author"], p["prints"], p["rating"]) for p in profiles],
                             [(12, True, 9, 4.5), (11, False, 5, None)])
            percent = []
            path = await cloud.makerworld_download("https://makerworld.com/en/models/5", self.root, percent.append)
            self.assertEqual((path.read_bytes(), percent[-1]), (body, 100))
            url = "https://makerworld.com/en/models/5#profileId-11"
            r = await self.client.post("/api/makerworld", json={"url": url, "progress_id": "1"})
            self.assertEqual(r.status, 400)
            self.assertEqual(list((self.root / "data/uploads").iterdir()), [])  # nothing left of the failed download

    async def test_retention_keeps_models_of_waiting_jobs(self):
        app = self.webapp[self.main.APP]
        app.keep_models = 2
        ids = []
        for n in range(4):
            ids.append((await self.upload("cube.stl", cube_stl(5).encode()))["file_id"])
            os.utime(self.root / "data/uploads" / ids[-1], (n, n))
            if n == 0:
                app.jobs["w"] = {"id": "w", "file_id": ids[0], "state": "queued", "created": 0}
        self.assertEqual({p.name for p in (self.root / "data/uploads").iterdir()}, {ids[0], ids[2], ids[3]})

    async def test_locked_printer_refuses_start(self):
        source = self.root / "x.gcode.3mf"
        source.write_bytes(b"x")
        await self.pipeline.add(SERIAL, source, [{"name": "x", "plate": 1, "objects": 1, "prediction_s": 1, "weight_g": 1,
                                                  "use_ams": False, "ams_mapping": "0", "options": {}}], {})
        self.supervisor.sensors |= {"mqtt_encryption": "on", "developer_lan_mode": "off"}
        self.assertTrue((await (await self.client.get(f"/api/printers/{SERIAL}/status")).json())["locked"])
        r = await self.client.post(f"/api/pipeline/{SERIAL}/release")
        self.assertEqual(r.status, 400)
        self.assertIn("developer mode", (await r.json())["error"])
        self.assertEqual((len((await self.queue())["items"]), self.supervisor.prints), (1, []))
        self.supervisor.sensors["developer_lan_mode"] = "on"
        self.assertEqual((await self.client.post(f"/api/pipeline/{SERIAL}/release")).status, 200)
        while not self.supervisor.prints:
            await asyncio.sleep(0.01)

    async def test_jobs_survive_restart_and_can_be_deleted(self):
        info = await self.upload("cube.stl", cube_stl(20).encode())
        first, _ = await self.slice_with(info, {})
        r = await self.client.post(f"/api/jobs/{first['id']}/print", json={"printer": SERIAL, "mapping": [1]})
        second = (await r.json())["id"]
        while len((await self.queue())["items"]) < 1:
            await asyncio.sleep(0.02)
        while (await (await self.client.get("/api/jobs")).json())[0]["state"] != "done":
            await asyncio.sleep(0.02)
        app = self.webapp[self.main.APP]
        app.save_job(dict(app.jobs[first["id"]], id="ab" * 16, state="slicing", output=None))

        jobs = self.main.App().jobs  # restart
        self.assertEqual({k: j["state"] for k, j in jobs.items()}, {first["id"]: "done", second: "done", "ab" * 16: "error"})
        self.assertEqual((await self.client.delete(f"/api/jobs/{first['id']}")).status, 200)
        self.assertFalse((self.root / "data/jobs" / first["id"]).exists())
        self.assertEqual((await self.client.get(f"/api/jobs/{second}/download")).status, 200)  # own copy
        app.jobs[second]["state"] = "slicing"
        self.assertEqual((await self.client.delete(f"/api/jobs/{second}")).status, 400)
        app.jobs[second]["state"] = "done"
        self.assertEqual((await self.client.delete("/api/jobs")).status, 200)
        self.assertEqual(await (await self.client.get("/api/jobs")).json(), [])
        self.assertEqual(len((await self.queue())["items"]), 1)  # the pipeline has its own files

    async def test_remove_stuck_print_and_clear(self):
        source = self.root / "x.gcode.3mf"
        source.write_bytes(b"x")
        item = {"name": "x", "plate": 1, "objects": 1, "prediction_s": 1, "weight_g": 1, "use_ams": False,
                "ams_mapping": "0", "options": {}}
        await self.pipeline.add(SERIAL, source, [item] * 3, {})
        self.assertEqual((await self.client.post(f"/api/pipeline/{SERIAL}/release")).status, 200)
        self.assertEqual((await self.client.delete(f"/api/pipeline/{SERIAL}")).status, 400)  # upload is running
        while (await self.queue())["current"]["state"] != "printing":
            await asyncio.sleep(0.02)
        stuck = (await self.queue())["current"]["id"]
        self.assertEqual((await self.client.delete(f"/api/pipeline/{SERIAL}/{stuck}")).status, 200)
        q = await self.queue()
        self.assertEqual((q["state"], len(q["items"])), ("waiting", 2))
        self.assertEqual((await self.client.delete(f"/api/pipeline/{SERIAL}")).status, 200)
        self.assertEqual((await self.queue())["state"], "empty")
        self.assertEqual([p.name for p in (self.root / "data/pipeline").iterdir()], ["pipeline.json"])

    async def test_stl_gets_a_picture(self):
        info = await self.upload("cube.stl", cube_stl(20).encode())
        job, _ = await self.slice_with(info, {})
        with zipfile.ZipFile(job["output"]) as z:
            sizes = [struct.unpack(">II", z.read(f"Metadata/plate_1{s}.png")[16:24]) for s in ("", "_small")]
            self.assertEqual(len(z.namelist()), len(set(z.namelist())))
        self.assertEqual(sizes, [(512, 512), (128, 128)])
        self.assertEqual((await self.client.get(f"/api/jobs/{job['id']}/image")).content_type, "image/png")
        await self.client.post(f"/api/jobs/{job['id']}/print", json={"printer": SERIAL, "mapping": [1]})
        while not (items := (await self.queue())["items"]):
            await asyncio.sleep(0.02)
        self.assertEqual((await self.client.get(f"/api/pipeline/{SERIAL}/{items[0]['id']}/image")).status, 200)

    async def test_log_of_failed_job(self):
        info = await self.upload("cube.stl", cube_stl(20).encode())
        job = await self.run_job({"file_id": info["file_id"], "machine": "Bambu Lab P1S 0.4 nozzle",
                                  "process": "0.20mm Standard @BBL X1C", "filaments": ["missing"]})
        self.assertEqual(job["state"], "error")
        data = await (await self.client.get("/api/log")).json()
        self.assertIn(("ERROR", f"cube.stl: {job['message']}"), [(e["level"], e["text"]) for e in data["entries"]])
        self.assertEqual([(s["id"], s["file"]) for s in data["slicer"]], [(job["id"], "cube.stl")])
        self.assertEqual((await self.client.get(f"/api/log/slicer/{job['id']}")).status, 200)
        self.assertEqual((await self.client.get("/api/log/slicer/..%2F..%2Fcloud.json")).status, 404)

    async def test_live_status(self):
        self.supervisor.status = "running"
        self.supervisor.sensors.update(print_progress="42", remaining_time="1.5", nozzle_temp="220")
        status = await (await self.client.get(f"/api/printers/{SERIAL}/status")).json()
        self.assertEqual((status["print_status"], status["print_progress"], status["remaining_s"], status["nozzle_temp"]),
                         ("running", "42", 5400, "220"))
        self.assertIsNone(status["subtask_name"])

    async def test_filament_library_and_favorites(self):
        self.assertEqual((await self.client.get("/api/filaments")).status, 400)  # no login
        cloud = self.webapp[self.main.APP].cloud
        cloud.state = {"token": "t", "region": "global", "email": "e"}
        answers = {"/my/filament/v2": {"hits": [{"filamentVendor": "Bambu Lab", "filamentType": "PLA", "filamentName":
                   "PLA Basic", "filamentId": "GFA00", "color": "#00AE42FF", "netWeight": 3, "totalNetWeight": 1000}]},
                   "/my/preference": {"uid": 7}, "/favorites/designs/7": {"total": 1, "hits": [{"id": 5, "title": "Clip"}]}}

        async def request(method, url, **kwargs):
            return next((v for k, v in answers.items() if url.endswith(k)), {})
        cloud._request = request
        self.assertEqual((await (await self.client.get("/api/filaments")).json())[0]["net_g"], 3)
        favorites = await (await self.client.get("/api/makerworld/favorites")).json()
        self.assertEqual(favorites["hits"][0]["id"], 5)
        info = await self.upload("cube.stl", cube_stl(20).encode())
        job = await self.run_job({"file_id": info["file_id"], "printer": SERIAL, "machine": "Bambu Lab P1S 0.4 nozzle",
                                  "process": "0.20mm Standard @BBL X1C", "print": "queue", "mapping": [1],
                                  "filaments": ["Bambu PLA Basic @BBL P1S 0.4 nozzle"]})
        self.assertEqual(job["warnings"], ["AMS 1 / 2: 4 g needed, 3 g left on the spool"], job["message"])

    async def test_copies_that_cannot_be_arranged_are_printed_one_by_one(self):
        real_run = slicer.run

        for drop in (False, True):  # slicer error / objects silently missing
            async def run(cmd, out_dir, on_progress):
                if "--clone-objects" not in cmd:
                    return await real_run(cmd, out_dir, on_progress)
                if not drop:
                    raise slicer.SliceError("cannot be arranged")
                i = cmd.index("--clone-objects")
                return await real_run(cmd[:i] + cmd[i + 2:], out_dir, on_progress)
            slicer.run = run
            try:
                info = await self.upload("cube.stl", cube_stl(20).encode())
                job = await self.run_job({"file_id": info["file_id"], "machine": "Bambu Lab P1S 0.4 nozzle",
                                          "process": "0.20mm Standard @BBL X1C", "copies": 3,
                                          "filaments": ["Bambu PLA Basic @BBL P1S 0.4 nozzle"]})
            finally:
                slicer.run = real_run
            self.assertEqual(job["state"], "done", job["message"])
            self.assertEqual([(p["plate"], p["objects"]) for p in job["report"]["plates"]], [(1, 1)] * 3)

    async def slicer_service(self, key: str = "k" * 16) -> None:
        """Real service on another port, used by the app."""
        server = TestServer(remote.create_service("k" * 16))
        await server.start_server()
        self.addAsyncCleanup(server.close)
        self.webapp[self.main.APP].remote = remote.RemoteSlicer(str(server.make_url("")), key)

    async def test_slicing_on_another_computer(self):
        # Compares the input: BambuStudio itself varies the G-code of the same input slightly.
        inputs, build = [], slicer.build_command

        def recorded(src, out, plate, settings, filaments, *rest):
            inputs.append((src.name, src.read_bytes(), plate, [f.read_bytes() for f in settings],
                           [f and f.read_bytes() for f in filaments], rest))
            return build(src, out, plate, settings, filaments, *rest)

        slicer.build_command = recorded
        self.addCleanup(setattr, slicer, "build_command", build)
        info = await self.upload("cube.stl", cube_stl(20).encode())
        body = {"file_id": info["file_id"], "machine": "Bambu Lab P1S 0.4 nozzle", "process": "0.20mm Standard @BBL X1C",
                "copies": 3, "filaments": ["Bambu PLA Basic @BBL P1S 0.4 nozzle"]}
        local = await self.run_job(body)
        await self.slicer_service()
        # The app itself must not slice any more.
        steps = []
        app = self.webapp[self.main.APP]
        progress = app.slicing_progress
        app.slicing_progress = lambda job: lambda percent, step: (steps.append(step), progress(job)(percent, step))
        far = await self.run_job(body)
        self.assertEqual((local["state"], far["state"]), ("done", "done"), far["message"])
        self.assertEqual(len(inputs), 2)
        self.assertEqual(inputs[0], inputs[1])
        self.assertEqual([p["objects"] for p in far["report"]["plates"]], [p["objects"] for p in local["report"]["plates"]])
        self.assertTrue(steps)
        self.assertGreater((Path(far["output"]).parent / "slicer.log").stat().st_size, 20)
        project = await self.upload("project.3mf", Path(far["output"]).read_bytes())
        job = await self.run_job({"file_id": project["file_id"], "machine": "Bambu Lab P1S 0.4 nozzle"})
        self.assertEqual(job["state"], "done", job["message"])  # 3MF with an empty filament entry
        # The reason of the slicer arrives.
        info = await self.upload("huge.stl", cube_stl(400).encode())
        job = await self.run_job(body | {"file_id": info["file_id"], "copies": 1})
        self.assertEqual(job["state"], "error")
        self.assertIn("plate is empty or has no object fully inside", job["message"])

    async def test_slicer_service_not_usable(self):
        info = await self.upload("cube.stl", cube_stl(20).encode())

        async def message(copies=1):
            job = await self.run_job({"file_id": info["file_id"], "machine": "Bambu Lab P1S 0.4 nozzle", "copies": copies,
                                      "process": "0.20mm Standard @BBL X1C", "filaments": ["Bambu PLA Basic @BBL P1S 0.4 nozzle"]})
            self.assertEqual(job["state"], "error")
            return job["message"]

        await self.slicer_service(key="wrong")
        self.assertEqual(await message(), "the slicer service does not accept the slicer key")
        app = self.webapp[self.main.APP]
        app.remote = remote.RemoteSlicer("127.0.0.1:1", "")
        self.assertIn("slicer service http://127.0.0.1:1 not reachable", await message(copies=3))
        for version, side in (("0.3.9", "the slicer service"), ("99.0.0", "the app")):
            async def answer(request, version=version):
                return web.json_response({"version": version})
            other = web.Application()
            other.router.add_get("/info", answer)
            server = TestServer(other)
            await server.start_server()
            self.addAsyncCleanup(server.close)
            app.remote = remote.RemoteSlicer(str(server.make_url("")), "")
            self.assertEqual(await message(), f"the slicer service has version {version}, the app {remote.VERSION}: update {side}")
        app.remote, slicer.BAMBU_STUDIO, real = None, "/missing", slicer.BAMBU_STUDIO
        try:
            self.assertIn("no slicer on this computer", await message())
        finally:
            slicer.BAMBU_STUDIO = real

    async def test_service_checks_jobs_and_stops_the_slicer(self):
        await self.slicer_service()
        far = self.webapp[self.main.APP].remote
        started, stopped = asyncio.Event(), asyncio.Event()

        async def run(cmd, out_dir, on_progress):
            started.set()
            try:
                await asyncio.sleep(60)
            finally:
                stopped.set()

        async with ClientSession(headers={"Authorization": f"Bearer {far.key}"}) as s:
            for name in ("../a.stl", "a.sh", ""):
                form = FormData()
                form.add_field("job", json.dumps({"name": name}))
                form.add_field("model", b"x", filename="model")
                async with s.post(f"{far.url}/slice", data=form) as r:
                    self.assertEqual(r.status, 400, name)
        model = self.root / "a.stl"
        model.write_text(cube_stl(20))
        real_run, slicer.run, remote.HEARTBEAT_S, real_beat = slicer.run, run, 0.5, remote.HEARTBEAT_S
        try:
            job = asyncio.create_task(far.slice(model, self.root, 1, [], [None], None, True, 1, lambda *a: None))
            await asyncio.wait_for(started.wait(), 10)
            job.cancel()  # app stopped or connection lost
            await asyncio.wait_for(stopped.wait(), 10)
        finally:
            slicer.run, remote.HEARTBEAT_S = real_run, real_beat

    async def test_canceled_slicer_process_ends(self):
        out = self.root / "sleep"
        out.mkdir()
        fake = out / "slicer"
        fake.write_text(f"#!/bin/sh\necho $$ > {out}/pid\nexec sleep 60\n")
        fake.chmod(0o755)
        job = asyncio.create_task(slicer.run([str(fake)], out))
        while not (out / "pid").exists() or not (out / "pid").read_text().strip():
            await asyncio.sleep(0.05)
        pid = int((out / "pid").read_text())
        job.cancel()
        await asyncio.gather(job, return_exceptions=True)
        await asyncio.sleep(0.5)
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    async def test_restart_during_upload_halts(self):
        from app.pipeline import Pipeline

        async def changed(serial):
            pass
        directory = self.root / "restart"
        p = Pipeline(directory, changed)
        source = self.root / "x.3mf"
        source.write_bytes(b"x")
        await p.add(SERIAL, source, [{"name": "x", "plate": 1}], {})
        q = p.queues[SERIAL]
        q["current"] = dict(q["items"].pop(0), state="uploading")
        await p._save(SERIAL)
        state = Pipeline(directory, changed).state(SERIAL)
        self.assertEqual((state["state"], len(state["items"])), ("halted", 1))

    async def test_stl_slice_and_print(self):
        meta = await (await self.client.get("/api/meta")).json()
        self.assertEqual(meta["printers"], [{"serial": SERIAL, "name": "Workshop P1S", "device_type": "P1S"}])
        info = await self.upload("cube.stl", cube_stl(20).encode())
        filament = "Bambu PLA Basic @BBL P1S 0.4 nozzle"
        m = await (await self.client.get("/api/mapping", params={"file_id": info["file_id"], "printer": SERIAL,
                                                                  "filament": filament})).json()
        self.assertEqual(m["suggestion"], [1])  # PLA tray
        job = await self.run_job({"file_id": info["file_id"], "printer": SERIAL, "machine": "Bambu Lab P1S 0.4 nozzle",
                                  "process": "0.20mm Standard @BBL X1C", "filaments": [filament], "print": "now",
                                  "mapping": m["suggestion"], "options": {"timelapse": True}})
        self.assertEqual(job["state"], "done", job["message"])
        self.assertIn("first print starting", job["message"])
        await asyncio.gather(*self.pipeline.tasks)
        self.assertEqual((await self.queue())["current"]["upload"], "ha-bambulab")
        call = self.supervisor.prints[-1]
        self.assertEqual((call["device_id"], call["plate"], call["use_ams"], call["ams_mapping"], call["timelapse"]),
                         ("dev1", 1, True, "1", True))
        cached = ha.CACHE_ROOT / SERIAL / "prints" / call["filepath"]
        self.assertTrue(cached.name.startswith(f"{cached.stat().st_size}-"))

    async def test_other_material_needs_confirmation_and_stl_gets_tray_color(self):
        info = await self.upload("cube.stl", cube_stl(20).encode())
        job = await self.run_job({"file_id": info["file_id"], "printer": SERIAL, "machine": "Bambu Lab P1S 0.4 nozzle",
                                  "process": "0.20mm Standard @BBL X1C", "filaments": ["Bambu PLA Basic @BBL P1S 0.4 nozzle"],
                                  "print": "now", "mapping": [0]})  # PETG tray
        self.assertIn("not started: sliced for PLA, but AMS 1 / 1 holds PETG", job["message"])
        self.assertEqual(job["report"]["plates"][0]["filaments"][0]["color"], "#FFFFFF")
        status, body = await self.release()
        self.assertEqual((status, body["confirm"], self.supervisor.prints), (400, True, []))
        with self.assertLogs("app.pipeline", "INFO") as logs:
            r = await self.client.post(f"/api/pipeline/{SERIAL}/release", json={"confirmed": True})
            await asyncio.gather(*self.pipeline.tasks)
        self.assertEqual((r.status, len(self.supervisor.prints)), (200, 1))
        self.assertIn("(PLA from AMS 1 / 1: PETG #FFFFFF)", logs.output[0])

    async def test_theme_and_language_options(self):
        page = await (await self.client.get("/")).text()
        self.assertIn('<html data-theme="system" data-lang="system" lang="en">', page)
        (self.root / "data/options.json").write_text(json.dumps({"theme": "dark", "language": "de"}))
        app = self.main.App()
        self.assertEqual((app.theme, app.language), ("dark", "de"))

    async def test_notifications_and_release_from_the_phone(self):
        source = self.root / "x.gcode.3mf"
        source.write_bytes(b"x")
        item = {"plate": 1, "objects": 1, "prediction_s": 6480, "weight_g": 71.2, "use_ams": True, "ams_mapping": "1",
                "options": {}, "filaments": [{"id": 1, "type": "PLA"}]}
        await self.pipeline.add(SERIAL, source, [dict(item, name=n) for n in "abc"], {})
        notifier = Notifier({"notify_phones": "notify.mobile_app_test, not valid!"}, self.pipeline)
        self.webapp[self.main.APP].notifier = notifier
        self.assertEqual(notifier.phones, ["mobile_app_test"])
        sent = self.supervisor.notifications

        async def event(kind, **data):
            await self.supervisor.notifier.send_json({"id": 1, "type": "event", "event": {
                "event_type": kind, "data": {"device_id": "dev1", **data}}})

        async def wait(condition):
            async with asyncio.timeout(15):
                while not condition():
                    await asyncio.sleep(0.02)

        def state():
            return self.pipeline.state(SERIAL)

        listener = asyncio.create_task(notifier.run())
        try:
            await wait(lambda: self.supervisor.notifier)
            self.assertEqual(self.supervisor.subscriptions[2]["trigger"]["entity_id"], ["sensor.print_status"])
            await self.pipeline.release(SERIAL)
            await wait(lambda: state()["current"]["state"] == "printing")
            self.supervisor.status = "running"
            await self.pipeline.poll()
            await event("bambu_lab_event", type="event_print_started")  # switched off
            await self.supervisor.notifier.send_json({"id": 3, "type": "event", "event": {
                "variables": {"trigger": {"entity_id": "sensor.print_status"}}}})
            await wait(lambda: len(sent) == 1)
            self.assertEqual((sent[0]["title"], sent[0]["message"]), ("Workshop P1S", "Druck pausiert: a"))
            self.supervisor.status = "finish"
            await event("bambu_lab_event", type="event_print_finished")
            await self.pipeline.poll()
            await wait(lambda: len(sent) == 2)
            self.assertEqual(sent[1]["message"], "Fertig: a\nAls Nächstes: b (1 h 48 min, 71 g). Ist die Platte leer?")
            self.assertEqual(state()["last_finished"], "a")
            def snapshots():
                return {f"/media/local/bamflow/{f.name}": f.read_bytes() for f in (ha.CACHE_ROOT.parent / "bamflow").iterdir()}
            self.assertEqual(sent[0]["data"]["image"], "/api/image_proxy/image.p1s")
            self.assertEqual(snapshots(), {sent[1]["data"]["image"]: b"jpeg 1"})
            self.supervisor.camera = b"jpeg 2"
            newer = await ha.picture(SERIAL, live=True)
            self.assertEqual(snapshots(), {newer: b"jpeg 2"})  # the older one is deleted
            self.assertEqual({s["data"]["clickAction"] for s in sent}, {f"/app/{ha.app_slug()}"})
            self.supervisor.camera = b""  # available, but the printer sends no pictures
            self.assertEqual(await ha.picture(SERIAL, live=True), "/api/image_proxy/image.p1s")
            tap = sent[1]["data"]["actions"][0]["action"]
            await event("mobile_app_notification_action", action=tap)
            await wait(lambda: len(self.supervisor.prints) == 2)
            await wait(lambda: state()["current"]["state"] == "printing")
            self.supervisor.status = "running"
            await self.pipeline.poll()
            self.supervisor.status = "failed"
            await event("bambu_lab_event", type="event_print_failed")
            await wait(lambda: len(sent) == 3)
            await self.pipeline.poll()
            self.assertEqual(state()["state"], "halted")
            await event("bambu_lab_event", type="event_printer_error", code="0300_0100", error="Heizbett")
            await wait(lambda: len(sent) == 4)
            self.assertEqual([s["message"] for s in sent[2:]], ["Druck fehlgeschlagen: b", "Fehler 0300_0100: Heizbett"])
            # An old notification must not release another print.
            await self.pipeline.remove(SERIAL, state()["items"][0]["id"])
            await event("mobile_app_notification_action", action=tap)
            await wait(lambda: len(sent) == 5)
            self.assertEqual(sent[4]["message"], "Nächster Druck nicht gestartet: Die Pipeline hat sich geändert, bitte in BamFlow nachsehen")
            self.assertEqual((len(self.supervisor.prints), len(state()["items"])), (2, 1))
        finally:
            listener.cancel()

    async def test_job_notifications_never_disturb_the_job(self):
        notifier = Notifier({"notify_phones": "mobile_app_test, mobile_app_gone", "notify_start": True, "language": "en"}, self.pipeline)
        with self.assertLogs("app.notify", "WARNING") as logs:
            notifier.job({"id": "1", "file": "a.stl", "state": "error", "message": "too large"})
            notifier.job({"id": "2", "file": "b.stl", "state": "done", "report": {"prediction_s": 3600, "weight_g": 5}})
            notifier.job({"id": "3", "state": "done"})  # incomplete
            await asyncio.wait(set(notifier.tasks))
            await asyncio.sleep(0)
        self.assertEqual({s["message"] for s in self.supervisor.notifications},
                         {"Slicing failed: a.stl: too large", "Sliced: b.stl (1 h 0 min, 5 g)"})
        self.assertEqual(len(logs.output), 3)

    async def test_material_warning_of_the_next_print(self):
        source = self.root / "x.gcode.3mf"
        source.write_bytes(b"x")
        item = {"name": "x", "plate": 1, "objects": 1, "prediction_s": 60, "weight_g": 1, "use_ams": True,
                "ams_mapping": "0", "options": {}, "filaments": [{"id": 1, "type": "PLA"}]}
        await self.pipeline.add(SERIAL, source, [item], {})
        app = self.webapp[self.main.APP]
        published = json.loads(app.entities.retained[f"bamflow/pipeline/{SERIAL}"])
        self.assertEqual(published["material_warning"], "sliced for PLA, but AMS 1 / 1 holds PETG")
        self.assertEqual((published["next_print_time_s"], published["next_weight_g"]), (60, 1))

    async def test_card_installation(self):
        config = self.root / "config"
        config.mkdir()
        (config / "configuration.yaml").write_text("x")
        with mock.patch.object(card, "WWW", config / "www"), mock.patch("socket.gethostname", return_value="abc-bamflow"):
            await card.run()
            entry = self.supervisor.resources[0]
            self.assertRegex(entry["url"], r"^/local/bamflow-card\.js\?app=abc_bamflow&v=[0-9a-f]{8}$")
            self.assertEqual(entry["res_type"], "module")
            url, entry["url"] = entry["url"], "/local/bamflow-card.js"  # added by hand
            (config / "www/bamflow-card.js").write_text("old")
            await card.run()
            with self.assertNoLogs("app.card"):
                await card.run()
        self.assertEqual([r["url"] for r in self.supervisor.resources], [url])
        self.assertEqual((config / "www/bamflow-card.js").read_bytes(), card.SOURCE.read_bytes())
        self.assertEqual({str(p.relative_to(config)) for p in config.rglob("*")},
                         {"configuration.yaml", "www", "www/bamflow-card.js"})

    async def test_3mf_for_other_printer_uses_equivalent_presets(self):
        # Project made for the X1C, sliced for the P1S with the presets of the 3MF.
        out = self.root / "proj"
        out.mkdir()
        stl = out / "cube.stl"
        stl.write_text(cube_stl(15))
        from app.profiles import Profiles
        profiles = Profiles(PROFILES)
        files = []
        for ptype, name in (("machine", "Bambu Lab X1 Carbon 0.4 nozzle"), ("process", "0.16mm Optimal @BBL X1C"),
                            ("filament", "Bambu PLA Basic @BBL X1C")):
            config = profiles.full_config(ptype, profiles.raw(ptype, name))
            if ptype == "process":
                config["sparse_infill_density"] = "37%"  # project change that must survive
            path = out / f"{ptype}.json"
            path.write_text(json.dumps(config))
            files.append(path)
        cmd = slicer.build_command(stl, out, 0, files[:2], files[2:], "Textured PEI Plate", True)
        cmd[cmd.index("--slice"):cmd.index("--slice") + 2] = []  # project only, not sliced
        cmd[cmd.index("--export-3mf") + 1] = "proj.3mf"
        proc = await asyncio.create_subprocess_exec(*cmd, cwd=out)
        self.assertEqual(await proc.wait(), 0)
        info = await self.upload("proj.3mf", (out / "proj.3mf").read_bytes())
        self.assertEqual(info["machine"], "Bambu Lab X1 Carbon 0.4 nozzle")
        job = await self.run_job({"file_id": info["file_id"], "printer": SERIAL, "machine": "Bambu Lab P1S 0.4 nozzle",
                                  "print": False})
        self.assertEqual(job["state"], "done", job["message"])
        settings = json.loads(zipfile.ZipFile(job["output"]).read("Metadata/project_settings.config"))
        self.assertEqual(settings["printer_settings_id"], "Bambu Lab P1S 0.4 nozzle")
        self.assertEqual(settings["filament_settings_id"][0], "Bambu PLA Basic @BBL P1S 0.4 nozzle")
        self.assertEqual(settings["sparse_infill_density"], "37%")

        job = await self.run_job({"file_id": info["file_id"], "machine": "Bambu Lab P1S 0.4 nozzle", "copies": 4})
        self.assertEqual(job["state"], "done", job["message"])
        self.assertEqual([p["objects"] for p in job["report"]["plates"]], [4])
        settings = json.loads(zipfile.ZipFile(job["output"]).read("Metadata/project_settings.config"))
        self.assertEqual(settings["sparse_infill_density"], "37%")


if __name__ == "__main__":
    unittest.main()
