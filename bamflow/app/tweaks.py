"""Changes to process settings for one print job (supports, walls, infill, ...)."""

import json
import re
import zipfile
from pathlib import Path

BOOL = ("0", "1")
SOLID_PATTERNS = ("zig-zag", "monotonic", "alignedrectilinear")  # allowed at 100 % infill
DEFAULTS = {"brim_type": "auto_brim"}  # not contained in the system presets
VASE = {"wall_loops": "1", "top_shell_layers": "0", "sparse_infill_density": "0%", "enable_support": "0"}
# Allowed values, or (min, max, step)
SETTINGS: dict[str, tuple] = {
    "enable_support": BOOL,
    "support_type": ("tree(auto)", "normal(auto)"),
    "support_threshold_angle": (1, 89, 1),
    "support_on_build_plate_only": BOOL,
    "wall_loops": (1, 20, 1),
    "sparse_infill_density": (0, 100, 1),
    "sparse_infill_pattern": ("grid", "gyroid", "cubic", "adaptivecubic", "crosshatch", "honeycomb", "3dhoneycomb", "triangles",
                              "tri-hexagon", "lightning", "line", "concentric", "zig-zag", "alignedrectilinear"),
    "layer_height": (0.04, 0.6, 0.01),
    "top_shell_layers": (0, 50, 1),
    "bottom_shell_layers": (0, 50, 1),
    "brim_type": ("auto_brim", "no_brim", "outer_only"),
    "brim_width": (0, 30, 0.5),
    "raft_layers": (0, 10, 1),
    "seam_position": ("aligned", "back", "nearest", "random"),
    "ironing_type": ("no ironing", "top", "topmost", "solid"),
    "fuzzy_skin": ("none", "external", "all", "allwalls"),
    "spiral_mode": BOOL,
    "print_sequence": ("by layer", "by object"),
}


def spec(machine: dict) -> dict[str, tuple]:
    """Settings with the layer height range of the machine preset."""
    low, high = (float((machine.get(k) or [d])[0]) for k, d in (("min_layer_height", 0.04), ("max_layer_height", 0.6)))
    return SETTINGS | {"layer_height": (low, high, 0.01)}


def parse(values: dict, machine: dict) -> dict[str, str]:
    """Checked changes in the notation of the presets."""
    allowed, result = spec(machine), {}
    for key, value in values.items():
        if key not in allowed:
            raise ValueError(f"unknown setting: {key}")
        rule, text = allowed[key], str(value)
        if isinstance(rule[0], str):
            valid = text in rule
        else:
            valid = bool(re.fullmatch(r"\d+(\.\d+)?" if isinstance(rule[2], float) else r"\d+", text)) \
                and rule[0] <= float(text) <= rule[1]
        if not valid:
            raise ValueError(f"invalid value for {key}: {text}")
        result[key] = text + "%" if key == "sparse_infill_density" else text
    return result


def complete(changes: dict[str, str], current: dict) -> dict[str, str]:
    """Add what the slicer requires for a change, as the GUI does."""
    if changes.get("spiral_mode") == "1":
        return changes | VASE
    pattern = changes.get("sparse_infill_pattern") or current.get("sparse_infill_pattern")
    if changes.get("sparse_infill_density") == "100%" and pattern not in SOLID_PATTERNS:
        return changes | {"sparse_infill_pattern": "zig-zag"}
    return changes


def patch_3mf(src: Path, dst: Path, changes: dict[str, str]) -> None:
    """Project with the changes; they also replace the values of single objects, parts, plates and height ranges."""
    keys = "|".join(changes)
    with zipfile.ZipFile(src) as z, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as out:
        for entry in z.infolist():
            data = z.read(entry)
            if entry.filename == "Metadata/project_settings.config":
                config = json.loads(data)
                config.update(changes)
                # Listed keys survive when the slicer applies another process preset.
                different = config.get("different_settings_to_system") or [""]
                different[0] = ";".join(dict.fromkeys([k for k in different[0].split(";") if k] + list(changes)))
                config["different_settings_to_system"] = different
                data = json.dumps(config, indent=4)
            elif entry.filename == "Metadata/model_settings.config":
                data = re.sub(rf'\s*<metadata key="(?:{keys})" value="[^"]*"\s*/>', "", data.decode())
            elif entry.filename == "Metadata/layer_config_ranges.xml":
                data = re.sub(rf'\s*<option opt_key="(?:{keys})">[^<]*</option>', "", data.decode())
            elif entry.filename == "Metadata/layer_heights_profile.txt" and "layer_height" in changes:
                continue  # variable layer height
            out.writestr(entry, data)
