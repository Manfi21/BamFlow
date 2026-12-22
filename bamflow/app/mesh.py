"""Geometry of one 3MF plate for the 3D preview: meshes, placement and filament color per part."""

import base64
import re
import zipfile
from array import array
from pathlib import Path
from xml.parsers import expat

from . import slicer

ROOT = "3D/3dmodel.model"
MAX_XML_BYTES = 300 * 1024 * 1024
MAX_PARTS = 5000
MAX_DEPTH = 8
IDENTITY = [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0]


def plate_mesh(path: Path, plate: int) -> dict:
    """{"meshes": [{"v", "t"}], "parts": [{"mesh", "color", "matrix"}]}; matrix is the 4x3 row-vector form of 3MF.

    shortcut: painted colors are not shown, add them if a preview in the base color is not enough.
    """
    colors = [f["color"] for f in slicer.project_info(path)["filaments"]]
    with zipfile.ZipFile(path) as z:
        if sum(i.file_size for i in z.infolist() if i.filename.endswith(".model")) > MAX_XML_BYTES:
            raise slicer.SliceError("model too large for the 3D preview")
        config = ""
        if "Metadata/model_settings.config" in z.namelist():
            config = z.read("Metadata/model_settings.config").decode()
        items = slicer.plate_items(z.read(ROOT).decode(), config, plate)
        files: dict[str, dict] = {}
        meshes, index, parts = [], {}, []

        def add(file: str, object_id: str, matrix: list, settings: dict, extruder: str, depth: int) -> None:
            if file not in files:
                files[file] = _parse(z.read(file))
            obj = files[file].get(object_id)
            if obj is None or depth > MAX_DEPTH:
                raise slicer.SliceError("invalid object reference in 3MF")
            for ref_file, ref_id, ref_matrix in obj["components"]:
                part = settings.get(ref_id, {})
                if part.get("subtype", "normal_part") == "normal_part":
                    add(ref_file or file, ref_id, _multiply(ref_matrix, matrix), {}, part.get("extruder") or extruder,
                        depth + 1)
            if obj["t"]:
                if len(parts) >= MAX_PARTS:
                    raise slicer.SliceError("model too large for the 3D preview")
                key = (file, object_id)
                if key not in index:
                    index[key] = len(meshes)
                    meshes.append({k: base64.b64encode(obj[k].tobytes()).decode() for k in ("v", "t")})
                n = int(extruder or 1) - 1
                parts.append({"mesh": index[key], "color": colors[n] if 0 <= n < len(colors) else "", "matrix": matrix})

        for object_id, item in items:
            m = re.search(r'\btransform="([^"]+)"', item)
            extruder, settings = _object_settings(config, object_id)
            add(ROOT, object_id, _matrix(m.group(1) if m else None), settings, extruder, 0)
    return {"meshes": meshes, "parts": parts}


def _object_settings(config: str, object_id: str) -> tuple[str, dict]:
    """Extruder of the object and {part id: {subtype, extruder}}; extruder 0 means "as the object"."""
    m = re.search(rf'<object id="{object_id}">(.*?)</object>', config, re.S)
    if not m:
        return "1", {}
    head, *blocks = m.group(1).split("<part ")
    parts = {}
    for block in blocks:
        attrs = dict(re.findall(r'(\w+)="([^"]*)"', block.split(">", 1)[0]))
        extruder = slicer.meta(block, "extruder")
        parts[attrs.get("id")] = {"subtype": attrs.get("subtype", "normal_part"),
                                  "extruder": "" if extruder == "0" else extruder}
    return slicer.meta(head, "extruder") or "1", parts


def _parse(xml: bytes) -> dict:
    objects: dict[str, dict] = {}
    current: dict = {}

    def start(tag, a):
        nonlocal current
        if tag == "vertex":
            current["v"].extend((float(a["x"]), float(a["y"]), float(a["z"])))
        elif tag == "triangle":
            current["t"].extend((int(a["v1"]), int(a["v2"]), int(a["v3"])))
        elif tag == "object":
            current = objects[a["id"]] = {"v": array("f"), "t": array("I"), "components": []}
        elif tag == "component":
            file = next((v for k, v in a.items() if k.endswith(":path")), "").lstrip("/")
            current["components"].append((file, a["objectid"], _matrix(a.get("transform"))))

    parser = expat.ParserCreate()
    parser.StartElementHandler = start
    parser.Parse(xml, True)
    return objects


def _matrix(text: str | None) -> list:
    return [float(x) for x in text.split()] if text else IDENTITY


def _multiply(a: list, b: list) -> list:
    return [sum(a[i * 3 + k] * b[k * 3 + j] for k in range(3)) + (b[9 + j] if i == 3 else 0)
            for i in range(4) for j in range(3)]
