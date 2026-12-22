"""End-to-end: web API -> slice -> ha-bambulab cache upload -> print_project_file, against a fake Supervisor/HA.

Needs the BambuStudio CLI with generated *_full presets (container or BAMBU_STUDIO/BAMBU_PROFILES env).
"""

import asyncio
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path

from aiohttp import FormData, web
from aiohttp.test_utils import TestClient, TestServer

from app import ha, slicer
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
                     "target_nozzle_temp", "bed_temp", "subtask_name")]
    for name, data in (("core.config_entries", {"entries": entries}), ("core.device_registry", {"devices": devices}),
                       ("core.entity_registry", {"entities": entities})):
        (path / name).write_text(json.dumps({"data": data}))


class FakeSupervisor:
    def __init__(self, cache_root: Path):
        self.cache_root = cache_root
        self.prints = []
        self.status = "idle"
        self.sensors = {"nozzle_temp": "25", "target_nozzle_temp": "0", "bed_temp": "24"}
        self.app = web.Application()
        self.app.add_routes([
            web.get("/core/api/states/{entity}", self.state),
            web.post("/core/api/bambu_lab/ensure_cache_file", self.ensure),
            web.post("/core/api/services/bambu_lab/print_project_file", self.print_file),
        ])

    async def state(self, request):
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
        ok = local.is_file() and local.stat().st_size == body["expected_size"]
        return web.json_response({"status": "uploaded" if ok else "error"})

    async def print_file(self, request):
        self.prints.append(await request.json())
        return web.json_response([])


@unittest.skipUnless(Path(slicer.BAMBU_STUDIO).exists() and (PROFILES / "BBL" / "machine_full").is_dir(),
                     "BambuStudio CLI with generated *_full presets not available")
class EndToEndTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        for d in ("storage", "media/ha-bambulab", "data"):
            (root / d).mkdir(parents=True)
        fake_storage(root / "storage")
        os.environ.update(BAMBU_DATA=str(root / "data"), BAMBU_PROFILES=str(PROFILES))
        ha.STORAGE, ha.CACHE_ROOT = root / "storage", root / "media/ha-bambulab"
        self.supervisor = FakeSupervisor(ha.CACHE_ROOT)
        self.sv_server = TestServer(self.supervisor.app)
        await self.sv_server.start_server()
        ha.SUPERVISOR = str(self.sv_server.make_url("")).rstrip("/")
        import importlib

        from app import main
        importlib.reload(main)  # DATA from env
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
                                  "process": "0.20mm Standard @BBL X1C", "copies": 60, "print": "queue", "mapping": [1],
                                  "filaments": ["Bambu PLA Basic @BBL P1S 0.4 nozzle"]})
        self.assertEqual(job["state"], "done", job["message"])
        q = await self.queue()
        self.assertEqual((q["state"], sum(i["objects"] for i in q["items"])), ("waiting", 60))
        self.assertEqual([i["plate"] for i in q["items"]], [1, 2])
        self.assertEqual(self.supervisor.prints, [])  # nothing starts without a release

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
            async def run(cmd, out_dir):
                if "--clone-objects" not in cmd:
                    return await real_run(cmd, out_dir)
                if not drop:
                    raise slicer.SliceError("cannot be arranged")
                i = cmd.index("--clone-objects")
                return await real_run(cmd[:i] + cmd[i + 2:], out_dir)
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

    async def test_restart_during_upload_halts(self):
        from app.pipeline import Pipeline

        async def changed(serial):
            pass
        directory = self.root / "restart"
        p = Pipeline(directory, changed)
        source = self.root / "x.3mf"
        source.write_bytes(b"x")
        await p.add(SERIAL, source, [{"name": "x", "plate": 1}])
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
        self.assertTrue((ha.CACHE_ROOT / SERIAL / "prints" / call["filepath"]).is_file())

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
