"""BambuStudio system presets (BBL vendor) and flattening into full configs for the CLI."""

import json
from functools import lru_cache
from pathlib import Path

TYPES = ("machine", "process", "filament")
# Bambu cloud preset groups -> local preset types
CLOUD_TYPES = {"printer": "machine", "print": "process", "filament": "filament"}
# Keys that only describe the preset file itself
META_KEYS = {"include", "inherits", "instantiation", "setting_id", "base_id", "filament_id", "update_time", "user_id"}


class Profiles:
    def __init__(self, profiles_dir: Path, vendor: str = "BBL"):
        self.base = Path(profiles_dir) / vendor
        index = json.loads((Path(profiles_dir) / f"{vendor}.json").read_text())
        # Names resolve through the vendor index (as BambuStudio does), not file names.
        self.paths = {
            t: {e["name"]: self.base / e["sub_path"] for e in index[f"{t}_list"]} for t in TYPES
        }
        self.models = {e["name"]: self.base / e["sub_path"] for e in index["machine_model_list"]}
        self.resolve = lru_cache(maxsize=None)(self._resolve)
        self.raw = lru_cache(maxsize=None)(self._raw)

    def _raw(self, ptype: str, name: str) -> dict:
        path = self.paths[ptype].get(name)
        if path is None:
            raise KeyError(f"unknown {ptype} preset: {name}")
        return json.loads(path.read_text())

    def _resolve(self, ptype: str, name: str) -> dict:
        return self.flatten(ptype, self.raw(ptype, name))

    def flatten(self, ptype: str, data: dict, user: dict | None = None) -> dict:
        """Merge order as BambuStudio: parent (inherits), then includes, then own keys.

        `user` maps user preset names to their raw data for user presets inheriting user presets.
        """
        parent = data.get("inherits") or ""
        if not parent:
            out = {}
        elif user and parent in user:
            out = self.flatten(ptype, user[parent], user)
        else:
            out = dict(self.resolve(ptype, parent))
        for inc in _as_list(data.get("include")):
            out.update(self.resolve(ptype, inc))
        out.update(data)
        return out

    def full_config(self, ptype: str, data: dict, user: dict | None = None) -> dict:
        """Flattened preset as a standalone file for --load-settings / --load-filaments."""
        out = {k: v for k, v in self.flatten(ptype, data, user).items() if k not in META_KEYS}
        out["type"] = ptype
        if data.get("from") == "system":
            out["from"] = "system"
        else:
            # The CLI checks compatibility through the system parent of user presets.
            out["from"] = "User"
            out["inherits"] = self.system_parent(data, user)
        return out

    def system_parent(self, data: dict, user: dict | None = None) -> str:
        parent = data.get("inherits") or ""
        while user and parent in user:
            parent = user[parent].get("inherits") or ""
        return parent

    def names(self, ptype: str, machine: str | None = None) -> list[str]:
        """Selectable presets; process/filament filtered by compatibility with `machine`."""
        return self._names(ptype, machine)

    @lru_cache(maxsize=None)
    def filaments(self, machine: str | None = None) -> dict[str, dict]:
        """Filaments by the id the AMS uses, with manufacturer and nozzle temperatures."""
        result = {}
        for preset in self.names("filament", machine):
            data = self.resolve("filament", preset)
            vendor, kind, low, high = ((_as_list(data.get(k)) or [""])[0] for k in (
                "filament_vendor", "filament_type", "nozzle_temperature_range_low", "nozzle_temperature_range_high"))
            if data.get("filament_id") and kind and low and high:
                result.setdefault(data["filament_id"], {"id": data["filament_id"], "name": preset.split(" @")[0], "vendor": vendor or "Generic",
                                                        "type": kind, "low": int(low), "high": int(high)})
        return result

    @lru_cache(maxsize=None)
    def _names(self, ptype: str, machine: str | None) -> list[str]:
        result = []
        for name in self.paths[ptype]:
            data = self.raw(ptype, name)
            if data.get("instantiation") != "true":
                continue
            if machine and ptype != "machine" and machine not in data.get("compatible_printers", [machine]):
                continue
            result.append(name)
        return sorted(result)

    def machine_model(self, machine: str) -> dict:
        """Vendor printer model of a machine preset (model_id, default_bed_type, ...)."""
        model = self.resolve("machine", machine).get("printer_model", "")
        path = self.models.get(model)
        return json.loads(path.read_text()) if path else {}

    def compatible(self, ptype: str, name: str, machine: str) -> bool:
        return name in self.paths[ptype] and name in self.names(ptype, machine)

    def equivalent(self, ptype: str, name: str, machine: str) -> str | None:
        """Same preset for another machine ("Bambu PLA Basic @BBL X1C" -> "... @BBL P1S"), as the GUI does."""
        if self.compatible(ptype, name, machine):
            return name
        prefix = name.split(" @")[0] + " @"
        return next((n for n in self.names(ptype, machine) if n.startswith(prefix)), None)


def _as_list(value) -> list:
    if not value:
        return []
    return [value] if isinstance(value, str) else list(value)


def write_full_dirs(profiles_dir: Path, vendor: str = "BBL") -> int:
    """Write flattened system presets to <vendor>/<type>_full/<name>.json, where the CLI looks them up."""
    profiles = Profiles(profiles_dir, vendor)
    count = 0
    for ptype in TYPES:
        out_dir = profiles.base / f"{ptype}_full"
        out_dir.mkdir(exist_ok=True)
        for name in profiles.names(ptype):
            config = profiles.full_config(ptype, profiles.raw(ptype, name))
            # File name as the vendor sub_path ("PA/PET" -> "PA PET"), not the preset name
            (out_dir / profiles.paths[ptype][name].name).write_text(json.dumps(config, indent=4))
            count += 1
    return count


if __name__ == "__main__":
    import sys

    print(f"{write_full_dirs(Path(sys.argv[1]))} full presets written")
