"""Unit tests for presets, AMS mapping and slice metadata; CLI integration test if BambuStudio is present.

Run: python -m unittest discover -s tests   (from bamflow/)
"""

import asyncio
import json
import os
import re
import tempfile
import unittest
from unittest import mock
import zipfile
from pathlib import Path

import numpy as np

from app import applog, ha, mesh, render, slicer
from app.cloud import BambuCloud, CloudError, spool_warnings
from app.profiles import Profiles

PROFILES = Path(os.environ.get("BAMBU_PROFILES", "/opt/bambustudio/resources/profiles"))


def write_vendor(root: Path) -> None:
    presets = {
        "machine": [
            {"name": "common", "from": "system", "instantiation": "false", "a": "parent", "b": "parent"},
            {"name": "tpl", "c": "include"},
            {"name": "M1", "from": "system", "instantiation": "true", "inherits": "common", "include": ["tpl"],
             "b": "own", "c": "own", "printer_model": "Model 1"},
        ],
        "process": [{"name": "P @M1", "from": "system", "instantiation": "true", "compatible_printers": ["M1"]}],
        "filament": [
            {"name": "PLA @M0", "from": "system", "instantiation": "true", "compatible_printers": ["M0"]},
            {"name": "PLA @M1", "from": "system", "instantiation": "true", "compatible_printers": ["M1"]},
        ],
    }
    index = {"machine_model_list": [{"name": "Model 1", "sub_path": "machine/Model 1.json"}]}
    for ptype, items in presets.items():
        (root / "BBL" / ptype).mkdir(parents=True)
        index[f"{ptype}_list"] = []
        for p in items:
            sub = f"{ptype}/{p['name'].replace('/', ' ')}.json"
            (root / "BBL" / sub).write_text(json.dumps(p))
            index[f"{ptype}_list"].append({"name": p["name"], "sub_path": sub})
    (root / "BBL" / "machine" / "Model 1.json").write_text(json.dumps({"name": "Model 1", "model_id": "X99"}))
    (root / "BBL.json").write_text(json.dumps(index))


class ProfilesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        write_vendor(Path(self.tmp.name))
        self.p = Profiles(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_merge_order_parent_include_own(self):
        flat = self.p.resolve("machine", "M1")
        self.assertEqual((flat["a"], flat["b"], flat["c"]), ("parent", "own", "own"))

    def test_full_config_system_and_user(self):
        system = self.p.full_config("machine", self.p.raw("machine", "M1"))
        self.assertEqual(system["from"], "system")
        self.assertNotIn("include", system)
        user = {"Base mine": {"name": "Base mine", "inherits": "M1", "a": "user"}}
        mine = self.p.full_config("machine", {"name": "Mine", "inherits": "Base mine", "b": "mine"}, user)
        self.assertEqual((mine["from"], mine["inherits"], mine["a"], mine["b"]), ("User", "M1", "user", "mine"))

    def test_names_and_equivalent(self):
        self.assertEqual(self.p.names("filament", "M1"), ["PLA @M1"])
        self.assertEqual(self.p.equivalent("filament", "PLA @M0", "M1"), "PLA @M1")
        self.assertIsNone(self.p.equivalent("filament", "PETG @M0", "M1"))
        self.assertEqual(self.p.machine_model("M1")["model_id"], "X99")


class AmsTest(unittest.TestCase):
    TRAYS = [
        {"slot": 0, "type": "PLA", "color": "#FF0000", "empty": False},
        {"slot": 1, "type": "PLA", "color": "#0000FF", "empty": False},
        {"slot": 2, "type": "PETG", "color": "#000000", "empty": True},
        {"slot": ha.EXTERNAL, "type": "PETG", "color": "#FFFFFF", "empty": False},
    ]

    def test_slot_numbers(self):
        self.assertEqual(ha._slot("X1C_S_AMS_A1B2_tray_3", {"name": "X1C_S_AMS_2"}), 6)
        self.assertEqual(ha._slot("X1C_S_AMS_HT1_tray_1", {"name": "X1C_S_AMS_129"}), 17)
        self.assertEqual(ha._slot("X1C_S_ExternalSpool_external_spool", {"name": "x"}), ha.EXTERNAL)
        self.assertIsNone(ha._slot("X1C_S_AMS_A1B2_humidity", {"name": "X1C_S_AMS_1"}))

    def test_suggestion_by_type_and_color(self):
        filaments = [{"type": "PLA", "color": "#0011EE"}, {"type": "PETG", "color": "#FFFFFF"}, {"type": "TPU"}]
        self.assertEqual(ha.suggest_mapping(filaments, self.TRAYS), [1, ha.EXTERNAL, None])

    def test_ams_arguments(self):
        self.assertEqual(ha.ams_arguments([3, None, 0], [1, 3]), (True, "3,-1,0"))
        self.assertEqual(ha.ams_arguments([ha.EXTERNAL], [1]), (False, "0"))
        with self.assertRaises(ha.PrinterError):
            ha.ams_arguments([None, 1], [1])
        with self.assertRaises(ha.PrinterError):
            ha.ams_arguments([ha.EXTERNAL, 1], [1, 2])


class PreviewTest(unittest.TestCase):
    MODEL = """<model xmlns:p="x"><resources><object id="3"><components>
        <component p:path="/3D/Objects/a.model" objectid="1" transform="1 0 0 0 1 0 0 0 1 5 0 0"/>
        <component p:path="/3D/Objects/a.model" objectid="2"/></components></object></resources>
        <build><item objectid="3" transform="0 1 0 -1 0 0 0 0 1 100 0 0"/><item objectid="9"/></build></model>"""
    PART = """<model><resources><object id="1"><mesh><vertices><vertex x="0" y="0" z="0"/><vertex x="1" y="0" z="0"/>
        <vertex x="0" y="1" z="0"/></vertices><triangles><triangle v1="0" v2="1" v3="2"/></triangles></mesh></object>
        <object id="2"><mesh/></object></resources></model>"""
    CONFIG = """<config><object id="3"><metadata key="extruder" value="1"/><part id="1" subtype="normal_part">
        <metadata key="extruder" value="2"/></part><part id="2" subtype="modifier_part"></part></object>
        <plate><metadata key="plater_id" value="1"/><metadata key="plater_name" value="A &amp; B"/><model_instance>
        <metadata key="object_id" value="3"/><metadata key="instance_id" value="0"/></model_instance></plate></config>"""

    def test_bed_area(self):
        self.assertEqual(slicer.bed_area({"printable_area": ["0x0", "350x0", "350x320", "0x320"]}), [0, 0, 350, 320])
        for bad in ({}, {"printable_area": []}, {"printable_area": ["x"]}, {"printable_area": None}):
            self.assertIsNone(slicer.bed_area(bad))

    def test_plate_mesh_and_image(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "x.3mf"
            with zipfile.ZipFile(path, "w") as z:
                z.writestr("3D/3dmodel.model", self.MODEL)
                z.writestr("3D/Objects/a.model", self.PART)
                z.writestr("Metadata/model_settings.config", self.CONFIG)
                z.writestr("Metadata/project_settings.config",
                           '{"filament_type": ["PLA", "PLA"], "filament_colour": ["#111111", "#222222"]}')
                z.writestr("Auxiliaries/.thumbnails/thumbnail_small.png", b"project")
            result = mesh.plate_mesh(path, 1)
            self.assertEqual(len(result["meshes"]), 1)  # modifier not shown
            self.assertEqual(result["parts"][0]["color"], "#222222")
            # component offset (5, 0, 0) turned by 90 degrees, then moved by the item
            self.assertEqual(result["parts"][0]["matrix"], [0, 1, 0, -1, 0, 0, 0, 0, 1, 100, 5, 0])
            self.assertEqual(slicer.project_info(path)["plate_names"], ["A & B"])
            self.assertEqual(slicer.plate_image(path, 1), b"project")
            with zipfile.ZipFile(path, "a") as z:
                z.writestr("Metadata/plate_1.png", b"plate")
            self.assertEqual(slicer.plate_image(path, 1), b"plate")


class CloudLoginTest(unittest.IsolatedAsyncioTestCase):
    async def test_shared_login_own_login_and_code_without_password(self):
        with tempfile.TemporaryDirectory() as d:
            entry = {"domain": "bambu_lab", "data": {}, "options": {"auth_token": "ha", "region": "China", "email": "a"}}
            storage = {"entries": [{"domain": "other", "data": {"auth_token": "x"}}, entry]}
            with mock.patch.object(ha, "_storage", lambda name: storage):
                cloud = BambuCloud(Path(d) / "cloud.json", ha.cloud_account_sync)
                self.assertEqual((cloud.account["token"], cloud._api()), ("ha", "https://api.bambulab.cn"))
                calls = []

                async def post(url, body):
                    calls.append((url.rsplit("/v1/", 1)[1], body))
                    return {"accessToken": "own"} if "code" in body else {}
                cloud._post_login = post
                self.assertEqual(await cloud.login("b", "", "global"), "code")
                self.assertEqual(calls, [("user-service/user/sendemail/code", {"email": "b", "type": "codeLogin"})])
                await cloud.submit_code("123456")
                self.assertEqual(cloud.account["token"], "own")
                cloud.logout()
                self.assertEqual(cloud.account["token"], "ha")
                response = mock.MagicMock(status=401, text=mock.AsyncMock(return_value=""))
                with mock.patch("aiohttp.ClientSession.request") as request:
                    request.return_value.__aenter__.return_value = response
                    with self.assertRaises(CloudError):
                        await cloud.filaments()
                self.assertFalse(cloud.logged_in)
                entry["options"]["auth_token"] = "renewed"
                self.assertEqual(cloud.account["token"], "renewed")
                entry["options"]["auth_token"] = ""
                self.assertFalse(cloud.logged_in)


class RenderTest(unittest.TestCase):
    def test_numpy_runs_on_basic_cpus(self):
        basic = {"SSE", "SSE2", "SSE3", "NEON", "NEON_FP16", "NEON_VFPV4", "ASIMD"}  # every x86-64 / every arm64 CPU
        self.assertLessEqual(set(np._core._multiarray_umath.__cpu_baseline__), basic)

    def test_front_triangle_is_visible(self):
        x = np.array([[0, 8, 0], [0, 8, 0], [1, 3, 1]], float)
        y = np.array([[0, 0, 8], [0, 0, 8], [1, 1, 3]], float)
        z = np.array([[1] * 3, [5] * 3, [0] * 3], float)
        front = render._rasterize(x, y, z, 8).reshape(8, 8)
        self.assertEqual((front[0, 0], front[7, 7], set(front.ravel())), (1, -1, {-1, 1}))


class CloudStoreTest(unittest.TestCase):
    def test_damaged_login_does_not_stop_the_app(self):
        with tempfile.TemporaryDirectory() as d:
            store = Path(d) / "cloud.json"
            for text in ("", "{\"token\": \"a", "[]", "{}"):
                store.write_text(text)
                self.assertFalse(BambuCloud(store).logged_in, text)
            BambuCloud(store)._save("t", "global", "e")
            self.assertEqual((BambuCloud(store).account["token"], store.stat().st_mode & 0o777), ("t", 0o600))
            self.assertEqual([p.name for p in Path(d).iterdir()], ["cloud.json"])


class LogTest(unittest.TestCase):
    def test_entries_newest_first_with_traceback_and_rotated_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "a.log"
            Path(d, "a.log.1").write_text("2026-12-22T10:00:00+0100 INFO old\n")
            path.write_text("2026-12-22T11:00:00+0100 ERROR failed\nTraceback\n  line\n2026-12-22T12:00:00+0100 INFO new\n")
            entries = applog.entries(path, 10)
            self.assertEqual([e["text"] for e in entries], ["new", "failed\nTraceback\n  line", "old"])
            self.assertEqual(len(applog.entries(path, 2)), 2)

    def test_backup_holds_only_settings(self):
        config = (Path(__file__).parent.parent / "config.yaml").read_text()
        patterns = re.findall(r"^  - (.+)$", re.search(r"^backup_exclude:\n((?:  - .+\n)+)", config, re.M)[1], re.M)
        data = Path("/data/apps/data/local_bamflow")  # the Supervisor matches the path on the host
        files = ["options.json", "settings.json", "cloud.json", "uploads/1a", "jobs/1a", "pipeline/pipeline.json",
                 "pipeline/1a.gcode.3mf", "last_job.json", "last_job.gcode.3mf", "bamflow.log", "bamflow.log.1"]
        self.assertEqual([f for f in files if not any((data / f).match(p) for p in patterns)], files[:3])

    def test_version_has_changelog(self):
        root = Path(__file__).parent.parent
        version = re.search(r'^version: "(\d+\.\d+\.\d+(?:-beta\d+)?)"$', (root / "config.yaml").read_text(), re.M)[1]
        self.assertEqual(re.search(r"^## (.+)$", (root / "CHANGELOG.md").read_text(), re.M)[1], version)
        docs = root / "DOCS.md"  # not in the image
        if docs.exists():  # commands for the slicer service
            self.assertEqual(set(re.findall(r"\bV=(\S+)", docs.read_text())), {version})


class SpoolTest(unittest.TestCase):
    def test_warning_only_if_no_matching_spool_is_enough(self):
        trays = [{"slot": 0, "label": "AMS 1 / 1", "filament_id": "GFA00", "color": "#ffffff"},
                 {"slot": 1, "label": "AMS 1 / 2", "filament_id": "GFG99", "color": "#000000"}]
        spools = [{"filament_id": "GFA00", "color": "#FFFFFF", "net_g": 80},
                  {"filament_id": "GFA00", "color": "#FF0000", "net_g": 900}]
        self.assertEqual(spool_warnings({0: 80, 1: 500}, trays, spools), [])  # enough / not in the library
        self.assertEqual(spool_warnings({0: 81}, trays, spools),
                         ["AMS 1 / 1: 81 g needed, 80 g left on the spool"])


class SliceMetadataTest(unittest.TestCase):
    INFO = """<config><plate><metadata key="index" value="1"/><metadata key="printer_model_id" value=""/>
<metadata key="prediction" value="894"/><metadata key="weight" value="3.75"/>
<filament id="2" tray_info_idx="" type="PLA" color="#00AE42" used_m="1.24" used_g="3.75" group_id="0"/></plate></config>"""

    def test_report_and_model_id_patch(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "r.gcode.3mf"
            with zipfile.ZipFile(path, "w") as z:
                z.writestr("Metadata/slice_info.config", self.INFO)
                z.writestr("Metadata/plate_1.gcode", "G1")
            slicer.complete_output(path, "C12", {})
            report = slicer.slice_report(path, 1)
            self.assertEqual(report["prediction_s"], 894)
            self.assertEqual(report["filaments"], [{"id": 2, "type": "PLA", "color": "#00AE42", "used_g": 3.75}])
            with zipfile.ZipFile(path) as z:
                self.assertIn(b'value="C12"', z.read("Metadata/slice_info.config"))
                self.assertEqual(z.read("Metadata/plate_1.gcode"), b"G1")

    def test_command_keeps_3mf_filaments(self):
        cmd = slicer.build_command(Path("/in.3mf"), Path("/out"), 2, [Path("/m.json")], [None, Path("/f2.json")], None, False)
        self.assertIn("--load-filaments", cmd)
        self.assertEqual(cmd[cmd.index("--load-filaments") + 1], ";/f2.json")
        self.assertEqual(cmd[cmd.index("--slice") + 1], "2")


@unittest.skipUnless(Path(slicer.BAMBU_STUDIO).exists() and (PROFILES / "BBL" / "machine_full").is_dir(),
                     "BambuStudio CLI with generated *_full presets not available")
class CliIntegrationTest(unittest.TestCase):
    def test_slice_cube_for_p1s(self):
        profiles = Profiles(PROFILES)
        machine = "Bambu Lab P1S 0.4 nozzle"
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            stl = out / "cube.stl"
            stl.write_text(cube_stl(20))
            files = []
            for ptype, name in (("machine", machine), ("process", "0.20mm Standard @BBL X1C"),
                                ("filament", "Bambu PLA Basic @BBL P1S 0.4 nozzle")):
                path = out / f"{ptype}.json"
                path.write_text(json.dumps(profiles.full_config(ptype, profiles.raw(ptype, name))))
                files.append(path)
            cmd = slicer.build_command(stl, out, 1, files[:2], files[2:], "Textured PEI Plate", True)
            result = asyncio.run(slicer.run(cmd, out))
            slicer.complete_output(result, profiles.machine_model(machine)["model_id"], {})
            report = slicer.slice_report(result, 1)
            self.assertGreater(report["prediction_s"], 0)
            self.assertGreater(report["weight_g"], 0)
            with zipfile.ZipFile(result) as z:
                self.assertIn("Metadata/plate_1.gcode", z.namelist())
                self.assertIn(b'"printer_model_id" value="C12"', z.read("Metadata/slice_info.config"))


def cube_stl(size: float) -> str:
    v = [(0, 0, 0), (size, 0, 0), (size, size, 0), (0, size, 0),
         (0, 0, size), (size, 0, size), (size, size, size), (0, size, size)]
    faces = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4),
             (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)]
    body = "".join(
        "facet normal 0 0 0\nouter loop\n" + "".join("vertex %g %g %g\n" % v[i] for i in f) + "endloop\nendfacet\n"
        for f in faces)
    return f"solid cube\n{body}endsolid cube\n"


class NotifyTest(unittest.TestCase):
    def test_german_reasons(self):
        from app.notify import reason_de
        self.assertEqual(reason_de("print start failed: every used filament needs a tray"),
                         "Druckstart fehlgeschlagen: Jedes verwendete Filament braucht ein Fach")
        self.assertEqual(reason_de("sliced for PLA, but AMS 1 / 1 holds PETG"),
                         "Gesliced für PLA, in AMS 1 / 1 ist aber PETG. Zum Bestätigen BamFlow öffnen")
        self.assertEqual(reason_de("P1S is not ready (status: offline)"), "P1S ist nicht bereit (Status: offline)")
        self.assertEqual(reason_de("sliced for PLA, but A holds PETG; sliced for ABS, but B holds PLA").count("Gesliced für"), 2)
        self.assertEqual(reason_de("something {new}"), "something {new}")


if __name__ == "__main__":
    unittest.main()
