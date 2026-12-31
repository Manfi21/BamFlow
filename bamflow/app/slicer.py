"""BambuStudio CLI: slice STL/3MF into a printable .gcode.3mf and read project/slice metadata."""

import asyncio
import contextlib
import html
import json
import logging
import os
import re
import struct
import zipfile
from collections.abc import Callable
from pathlib import Path

from . import files

log = logging.getLogger(__name__)
BAMBU_STUDIO = os.environ.get("BAMBU_STUDIO", "/opt/bambustudio/AppRun")
SLICE_TIMEOUT_S = 1800
MAX_IMAGE_BYTES = 5 * 1024 * 1024


class SliceError(Exception):
    pass


def bed_area(settings: dict) -> list[float] | None:
    """[left, front, right, back] of the print bed in mm."""
    try:
        points = [tuple(map(float, p.split("x"))) for p in settings["printable_area"]]
        xs, ys = zip(*points)
    except (KeyError, ValueError, TypeError, AttributeError):  # missing or unusual
        return None
    return [min(xs), min(ys), max(xs), max(ys)]


def project_info(path: Path) -> dict:
    """Printer, presets, filaments and plates of a 3MF project (empty for STL)."""
    if path.suffix.lower() != ".3mf":
        return {"kind": "stl", "plates": 1, "plate_names": [""], "plate_images": [False], "filaments": []}
    with zipfile.ZipFile(path) as z:
        files.check_unpacked(z)  # every file from outside is read here first
        names = set(z.namelist())
        settings = {}
        if "Metadata/project_settings.config" in names:
            settings = json.loads(z.read("Metadata/project_settings.config"))
        plate_names = [""]
        if "Metadata/model_settings.config" in names:
            blocks = z.read("Metadata/model_settings.config").decode().split("<plate>")[1:]
            plate_names = [html.unescape(meta(b, "plater_name")) for b in blocks] or plate_names
    types = settings.get("filament_type", [])
    colours = settings.get("filament_colour", [])
    presets = settings.get("filament_settings_id", [])
    filaments = [
        {"type": t, "color": colours[i] if i < len(colours) else "", "preset": presets[i] if i < len(presets) else ""}
        for i, t in enumerate(types)
    ]
    return {
        "kind": "3mf",
        "plates": len(plate_names),
        "plate_names": plate_names,
        "plate_images": [f"Metadata/plate_{n}.png" in names for n in range(1, len(plate_names) + 1)],
        "printer_model": settings.get("printer_model", ""),
        "machine": settings.get("printer_settings_id", ""),
        "process": settings.get("print_settings_id", ""),
        "bed_type": settings.get("curr_bed_type", ""),
        "bed": bed_area(settings),
        "filaments": filaments,
    }


def stored_info(path: Path) -> dict:
    """project_info with the reports of the sliced plates and the plates that still have their model.

    Files sent to a printer often have only the G-code, or the model of one plate.
    """
    info = project_info(path)
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        model, config = (z.read(n).decode() if n in names else "" for n in ("3D/3dmodel.model", "Metadata/model_settings.config"))
    reports = slice_reports(path) if "Metadata/slice_info.config" in names else []
    model_plates = []
    for plate in range(1, info["plates"] + 1):
        with contextlib.suppress(SliceError):
            plate_items(model, config, plate)
            model_plates.append(plate)
    return dict(info, sliced=[r for r in reports if f"Metadata/plate_{r['plate']}.gcode" in names], model_plates=model_plates)


def project_settings(path: Path) -> dict:
    with zipfile.ZipFile(path) as z:
        return json.loads(z.read("Metadata/project_settings.config"))


def plate_image(path: Path, plate: int) -> bytes | None:
    """PNG of the plate, else the picture of the whole project (MakerWorld files often have only that)."""
    if path.suffix.lower() != ".3mf":
        return None
    with zipfile.ZipFile(path) as z:
        sizes = {i.filename: i.file_size for i in z.infolist()}
        for name in (f"Metadata/plate_{plate}.png", "Auxiliaries/.thumbnails/thumbnail_small.png",
                     "Auxiliaries/.thumbnails/thumbnail_middle.png"):
            if 0 < sizes.get(name, 0) <= MAX_IMAGE_BYTES:
                return z.read(name)
    return None


def build_command(input_path: Path, out_dir: Path, plate: int, settings: list[Path], filaments: list[Path | None],
                  bed_type: str | None, arrange: bool, clones: int = 1) -> list[str]:
    cmd = [BAMBU_STUDIO, "--debug", "2", "--outputdir", str(out_dir), "--slice", str(plate)]
    if settings:
        cmd += ["--load-settings", ";".join(str(p) for p in settings)]
    if any(filaments):
        # Empty entries keep the filament of the 3MF.
        cmd += ["--load-filaments", ";".join(str(p) if p else "" for p in filaments)]
    if bed_type:
        cmd += ["--curr-bed-type", bed_type]
    if arrange:
        cmd += ["--arrange", "1"]
    if clones > 1:
        cmd += ["--clone-objects", str(clones)]
    return cmd + ["--export-3mf", "result.gcode.3mf", str(input_path)]


def log_messages(text: str, kind: str = "found (?:NON_CRITICAL )?slicing warnings") -> list[str]:
    """Messages of the slicer log without duplicates."""
    return list(dict.fromkeys(m.strip() for m in re.findall(rf"(?:{kind}): (.+)", text)))


async def _read_progress(fifo: int, on_progress: Callable[[int, str], None]) -> None:
    reader = asyncio.StreamReader()
    transport, _ = await asyncio.get_running_loop().connect_read_pipe(
        lambda: asyncio.StreamReaderProtocol(reader), open(fifo, "rb", buffering=0))
    try:
        while line := await reader.readline():
            try:
                step = json.loads(line)
                on_progress(int(step["total_percent"]), step["message"])
            except (ValueError, KeyError):
                log.debug("slicer progress: unparseable line: %s", line.strip()[:200])
    finally:
        transport.close()


async def run(cmd: list[str], out_dir: Path, on_progress: Callable[[int, str], None] = lambda percent, step: None) -> Path:
    for name in ("result.json", "result.gcode.3mf"):  # of an earlier attempt
        (out_dir / name).unlink(missing_ok=True)
    log_path = out_dir / "slicer.log"
    start = log_path.stat().st_size if log_path.exists() else 0
    fifo = out_dir / "progress"
    fifo.unlink(missing_ok=True)
    os.mkfifo(fifo)
    # Read and write: opens without waiting for the slicer and never reports an end of file.
    progress = asyncio.create_task(_read_progress(os.open(fifo, os.O_RDWR | os.O_NONBLOCK), on_progress))
    cmd = [cmd[0], "--pipe", str(fifo), *cmd[1:]]
    with log_path.open("ab") as log:
        proc = await asyncio.create_subprocess_exec(*cmd, stdout=log, stderr=asyncio.subprocess.STDOUT, cwd=out_dir)
        try:
            await asyncio.wait_for(proc.wait(), SLICE_TIMEOUT_S)
        except TimeoutError:
            raise SliceError(f"slicer timeout after {SLICE_TIMEOUT_S} s")
        finally:
            if proc.returncode is None:  # timeout or canceled
                proc.kill()
            progress.cancel()
            fifo.unlink()
    result_file = out_dir / "result.json"
    result = json.loads(result_file.read_text()) if result_file.exists() else {}
    output = out_dir / "result.gcode.3mf"
    if proc.returncode != 0 or not output.exists():
        text = log_path.read_bytes()[start:].decode(errors="replace")
        # The reason in the log is more precise than the general error_string.
        reason = "; ".join(log_messages(text, "got error when validate|found slicing warnings"))
        tail = " | ".join(text.strip().splitlines()[-3:])
        raise SliceError(reason or result.get("error_string") or f"slicer exit code {proc.returncode}: {tail}")
    return output


def gcode_data(path: Path, plate: int) -> tuple[bytes, bool]:
    """G-code of a plate as stored in the archive and whether it is compressed (raw deflate, unpacked by the browser)."""
    with zipfile.ZipFile(path) as z:
        info = z.getinfo(f"Metadata/plate_{plate}.gcode")
    if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        raise SliceError("unsupported compression in the sliced file")
    with path.open("rb") as f:
        f.seek(info.header_offset + 26)
        name, extra = struct.unpack("<HH", f.read(4))
        f.seek(info.header_offset + 30 + name + extra)
        return f.read(info.compress_size), info.compress_type == zipfile.ZIP_DEFLATED


def slice_reports(path: Path) -> list[dict]:
    """Reports of all sliced plates."""
    with zipfile.ZipFile(path) as z:
        xml = z.read("Metadata/slice_info.config").decode()
    return [slice_report(path, int(meta(block, "index"))) for block in xml.split("<plate>")[1:]]


def slice_report(path: Path, plate: int) -> dict:
    """Print time, weight and used filaments of the sliced plate from slice_info.config."""
    with zipfile.ZipFile(path) as z:
        xml = z.read("Metadata/slice_info.config").decode()
    block = next((b for b in xml.split("<plate>")[1:] if f'key="index" value="{plate}"' in b), "")

    filaments = [
        {"id": int(m.group(1)), "type": m.group(2), "color": m.group(3), "used_g": float(m.group(4))}
        for m in re.finditer(r'<filament id="(\d+)"[^>]*? type="([^"]*)" color="([^"]*)"[^>]*? used_g="([^"]*)"', block)
    ]
    return {
        "plate": plate,
        "objects": block.count("<object "),
        "prediction_s": int(float(meta(block, "prediction") or 0)),
        "weight_g": float(meta(block, "weight") or 0),
        "filaments": filaments,
    }


def plates_without_image(path: Path) -> list[int]:
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
    return sorted(int(m[1]) for n in names if (m := re.fullmatch(r"Metadata/plate_(\d+)\.gcode", n))
                  and f"Metadata/plate_{m[1]}.png" not in names)


def complete_output(path: Path, model_id: str, images: dict[str, bytes]) -> None:
    """Add plate images and the printer model.

    The CLI leaves printer_model_id empty without its vendor data dir; the printer uses it to identify the target.
    """
    tmp = path.with_suffix(".tmp")
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            data = src.read(item)
            if item.filename == "Metadata/slice_info.config":
                data = data.replace(b'key="printer_model_id" value=""', f'key="printer_model_id" value="{model_id}"'.encode())
            if item.filename not in images:
                dst.writestr(item, data)
        for name, data in images.items():
            dst.writestr(name, data)
    tmp.replace(path)


_BUILD = re.compile(r"(<build\b[^>]*>)(.*?)(</build>)", re.S)


def _plate_block(config: str, plate: int) -> str:
    plates = re.findall(r"<plate>.*?</plate>", config, re.S)
    block = next((p for p in plates if re.search(rf'key="plater_id" value="{plate}"', p)), None)
    if block is None:
        raise SliceError(f"plate {plate} not found in 3MF")
    return block


def plate_items(model: str, config: str, plate: int) -> list[tuple[str, str]]:
    """(object id, <item> element) of the plate; all items if the 3MF has no plates."""
    wanted = None
    if "<plate>" in config:
        wanted = {
            (meta(i, "object_id"), int(meta(i, "instance_id") or 0))
            for i in re.findall(r"<model_instance>.*?</model_instance>", _plate_block(config, plate), re.S)
        }
    build = _BUILD.search(model)
    items, seen = [], {}
    for item in re.findall(r"<item\b[^>]*?/>", build.group(2) if build else ""):
        object_id = re.search(r'\bobjectid="(\d+)"', item).group(1)
        instance = seen.get(object_id, 0)
        seen[object_id] = instance + 1
        if wanted is None or (object_id, instance) in wanted:
            items.append((object_id, item))
    if not items:
        raise SliceError(f"plate {plate} of the 3MF has no objects")
    return items


def multiply_3mf(src: Path, dst: Path, plate: int, copies: int) -> int:
    """Project with only `plate`, its objects repeated `copies` times (the CLI clones objects of STL input only).

    Returns the number of objects. Positions are left to --arrange; object settings, painting and filaments stay with the objects.
    """
    with zipfile.ZipFile(src) as z:
        model = z.read("3D/3dmodel.model").decode()
        config = z.read("Metadata/model_settings.config").decode()
        items = [(i, re.sub(r'\s+p:UUID="[^"]*"', "", item)) for i, item in plate_items(model, config, plate)]
        plates = re.findall(r"<plate>.*?</plate>", config, re.S)
        block = _plate_block(config, plate)
        build = _BUILD.search(model)
        repeated = items * copies
        model = model[:build.start(2)] + "".join(i for _, i in repeated) + model[build.end(2):]

        count, instances = {}, []
        for object_id, _ in repeated:
            n = count[object_id] = count.get(object_id, -1) + 1
            instances.append(f'<model_instance><metadata key="object_id" value="{object_id}"/>'
                             f'<metadata key="instance_id" value="{n}"/></model_instance>')
        new_block = re.sub(r"<model_instance>.*?</model_instance>\s*", "", block, flags=re.S)
        new_block = re.sub(r'(key="plater_id" value=)"\d+"', r'\1"1"', new_block)
        new_block = new_block.replace("</plate>", "".join(instances) + "</plate>")
        first = config.index(plates[0])
        for p in plates:
            config = config.replace(p, "", 1)
        config = config[:first] + new_block + config[first:]
        # Placement of the assembly view refers to the old instances.
        config = re.sub(r"<assemble>.*?</assemble>", "", config, flags=re.S)
        with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as out:
            for entry in z.infolist():
                data = {"3D/3dmodel.model": model, "Metadata/model_settings.config": config}.get(entry.filename)
                out.writestr(entry, z.read(entry) if data is None else data)
    return len(repeated)


def meta(xml: str, key: str) -> str:
    m = re.search(rf'key="{key}" value="([^"]*)"', xml)
    return m.group(1) if m else ""
