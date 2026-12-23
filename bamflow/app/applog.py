"""App log: stdout (HA app log) and a size-limited file that survives restarts."""

import logging
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path

MAX_BYTES = 1024 * 1024  # per file; current + one old file = 2 MB
MAX_SLICER_BYTES = 512 * 1024
FIRST_LINE = re.compile(r"^(\d{4}-\d\d-\d\dT[\d:]+[+-]\d{4}) (DEBUG|INFO|WARNING|ERROR|CRITICAL) (.*)$")


def setup(path: Path) -> None:
    handlers = [logging.StreamHandler(), RotatingFileHandler(path, maxBytes=MAX_BYTES, backupCount=1, encoding="utf-8")]
    logging.basicConfig(level=logging.INFO, handlers=handlers, force=True, datefmt="%Y-%m-%dT%H:%M:%S%z",
                        format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)  # the page polls every 3 s


def text(path: Path) -> str:
    files = (path.with_name(path.name + ".1"), path)
    return "".join(p.read_text(encoding="utf-8", errors="replace") for p in files if p.exists())


def entries(path: Path, limit: int) -> list[dict]:
    """Newest entries first; tracebacks stay with their entry."""
    result: list[dict] = []
    for line in text(path).splitlines():
        m = FIRST_LINE.match(line)
        if m:
            result.append({"time": m[1], "level": m[2], "text": m[3]})
        elif result:
            result[-1]["text"] += "\n" + line
    return result[:-limit - 1:-1]


def slicer_logs(jobs: Path) -> list[dict]:
    """Jobs with a slicer log, newest first; the first line of the log is the model file."""
    result = []
    for path in jobs.glob("*/slicer.log"):
        with path.open(encoding="utf-8", errors="replace") as f:
            result.append({"id": path.parent.name, "file": f.readline().strip(), "time": path.stat().st_mtime})
    return sorted(result, key=lambda e: -e["time"])


def slicer_text(path: Path) -> str:
    """End of a slicer log."""
    with path.open("rb") as f:
        f.seek(max(0, path.stat().st_size - MAX_SLICER_BYTES))
        return f.read().decode(errors="replace")
