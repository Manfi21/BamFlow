"""Slicing on another computer: client in the app, service (python -m app.remote) on the x86-64 computer."""

import asyncio
import contextlib
import hmac
import json
import logging
import os
import re
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

import aiohttp
from aiohttp import web

from . import slicer

VERSION = re.search(r'^version: "(.+)"', (Path(__file__).parent.parent / "config.yaml").read_text(), re.M)[1]
PORT = 8098
MIN_KEY = 16
CHUNK = 1024 * 1024
HEARTBEAT_S = 5  # empty line while the slicer reports nothing
SILENCE_S = 60  # without any line the service is gone
log = logging.getLogger(__name__)


class RemoteError(Exception):
    """The service cannot be used. No SliceError: the model is not the reason, another attempt does not help."""


# --- client ----------------------------------------------------------------------------------------------------

class RemoteSlicer:
    def __init__(self, url: str, key: str):
        url = url.strip().rstrip("/")
        self.url = url if "://" in url else f"http://{url}"
        self.key = key.strip()

    @contextlib.asynccontextmanager
    async def _session(self):
        timeout = aiohttp.ClientTimeout(total=None, sock_connect=10, sock_read=SILENCE_S)
        try:
            headers = {"Authorization": f"Bearer {self.key}"}
            async with aiohttp.ClientSession(headers=headers, timeout=timeout) as session:
                yield session
        except (aiohttp.ClientError, TimeoutError, EOFError) as err:
            raise RemoteError(f"slicer service {self.url} not reachable: {err or type(err).__name__}") from err

    @staticmethod
    def _accepted(response: aiohttp.ClientResponse) -> None:
        if response.status == 401:
            raise RemoteError("the slicer service does not accept the slicer key")
        if response.status != 200:
            raise RemoteError(f"slicer service: HTTP {response.status}")

    async def _check(self, session: aiohttp.ClientSession) -> None:
        async with session.get(f"{self.url}/info") as r:
            self._accepted(r)
            version = str((await r.json()).get("version"))
        if version != VERSION:
            raise RemoteError(f"the slicer service has version {version}, the app {VERSION}: update "
                              + ("the app" if _number(version) > _number(VERSION) else "the slicer service"))

    async def check(self) -> None:
        async with self._session() as session:
            await self._check(session)

    async def slice(self, src: Path, out: Path, plate: int, settings: list[Path], filaments: list[Path | None],
                    bed_type: str | None, arrange: bool, clones: int, on_progress: Callable[[int, str], None]) -> Path:
        """As slicer.run: result.gcode.3mf in `out`, slicer output appended to slicer.log."""
        output = out / "result.gcode.3mf"
        output.unlink(missing_ok=True)  # of an earlier attempt
        job = {"name": src.name, "plate": plate, "settings": len(settings), "filaments": [bool(f) for f in filaments],
               "bed_type": bed_type, "arrange": arrange, "clones": clones}
        async with self._session() as session, contextlib.AsyncExitStack() as files:
            await self._check(session)
            form = aiohttp.FormData()
            form.add_field("job", json.dumps(job), content_type="application/json")
            parts = [("model", src), *((f"setting_{i}", p) for i, p in enumerate(settings)),
                     *((f"filament_{i}", p) for i, p in enumerate(filaments) if p)]
            for name, path in parts:
                form.add_field(name, files.enter_context(path.open("rb")), filename=name)
            async with session.post(f"{self.url}/slice", data=form) as r:
                self._accepted(r)
                while True:
                    line = await r.content.readline()
                    if not line:
                        raise EOFError("connection closed")
                    if not line.strip():
                        continue
                    message = json.loads(line)
                    if "percent" not in message:
                        break
                    on_progress(message["percent"], message["step"])
                with (out / "slicer.log").open("ab") as f:
                    await _receive(r.content, f, message["log"])
                if message["error"]:
                    raise slicer.SliceError(message["error"])
                with output.open("wb") as f:
                    await _receive(r.content, f, message["result"])
        return output


async def _receive(stream: aiohttp.StreamReader, file, size: int) -> None:
    while size:
        data = await stream.read(min(size, CHUNK))
        if not data:
            raise EOFError("connection closed")
        file.write(data)
        size -= len(data)


def _number(version: str) -> tuple:
    """Sortable; a beta comes before its release."""
    release, _, beta = version.partition("-")
    return [int(n) for n in re.findall(r"\d+", release)], not beta, [int(n) for n in re.findall(r"\d+", beta)]


# --- service ---------------------------------------------------------------------------------------------------

KEY = web.AppKey("key", str)
LOCK = web.AppKey("lock", asyncio.Lock)
routes = web.RouteTableDef()


@web.middleware
async def _authorize(request: web.Request, handler):
    if not hmac.compare_digest(request.headers.get("Authorization", "").encode(), f"Bearer {request.app[KEY]}".encode()):
        log.warning("%s: wrong key", request.remote)
        raise web.HTTPUnauthorized()
    return await handler(request)


@routes.get("/info")
async def _info(request: web.Request) -> web.Response:
    return web.json_response({"version": VERSION})


async def _read_job(request: web.Request, folder: Path) -> tuple:
    """Arguments of slicer.build_command; all files get names of the service, except the model (name of STL objects)."""
    job, model = None, None
    async for part in await request.multipart():
        if part.name == "job":
            job = await part.json()
            continue
        if job and part.name == "model":
            name = job["name"]
            if Path(name).name != name or Path(name).suffix.lower() not in (".stl", ".3mf"):
                raise ValueError("invalid model name")
            path = model = folder / "model" / name
        elif re.fullmatch(r"(setting|filament)_\d{1,3}", part.name or ""):
            path = folder / f"{part.name}.json"
        else:
            raise ValueError("unknown part")
        with path.open("wb") as f:
            while data := await part.read_chunk(CHUNK):
                f.write(data)
    if not model:
        raise ValueError("model missing")
    bed_type = job["bed_type"]
    return (model, folder / "out", int(job["plate"]), [folder / f"setting_{i}.json" for i in range(int(job["settings"]))],
            [folder / f"filament_{i}.json" if used else None for i, used in enumerate(job["filaments"])],
            str(bed_type) if bed_type else None, bool(job["arrange"]), int(job["clones"]))


@routes.post("/slice")
async def _slice(request: web.Request) -> web.StreamResponse:
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        for name in ("model", "out"):
            (folder / name).mkdir()
        try:
            args = await _read_job(request, folder)
        except (ValueError, KeyError, TypeError) as err:
            log.warning("invalid job: %r", err)
            raise web.HTTPBadRequest() from err
        response = web.StreamResponse()
        await response.prepare(request)

        progress: list[dict] = []

        async def work() -> Path:
            async with request.app[LOCK]:  # one job at a time
                log.info("%s: slicing", args[0].name)
                return await slicer.run(slicer.build_command(*args), folder / "out",
                                        lambda percent, step: progress.append({"percent": percent, "step": step}))

        task = asyncio.create_task(work())
        try:
            silent = 0
            while not task.done():
                await asyncio.wait([task], timeout=0.5)
                silent = 0 if progress else silent + 0.5
                if progress:
                    await response.write(json.dumps(progress[-1]).encode() + b"\n")
                    progress.clear()
                elif silent >= HEARTBEAT_S:
                    silent = 0
                    await response.write(b"\n")
        finally:  # the app is gone: stop the slicer
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        error = "" if not task.exception() else str(task.exception()) or type(task.exception()).__name__
        log.info("%s: %s", args[0].name, error or "sliced")
        slicer_log, result = folder / "out/slicer.log", folder / "out/result.gcode.3mf"
        sizes = {"log": slicer_log.stat().st_size if slicer_log.exists() else 0, "result": 0 if error else result.stat().st_size}
        await response.write(json.dumps({"error": error, **sizes}).encode() + b"\n")
        for path, size in ((slicer_log, sizes["log"]), (result, sizes["result"])):
            if size:
                with path.open("rb") as f:
                    while data := f.read(CHUNK):
                        await response.write(data)
        await response.write_eof()
        return response


def create_service(key: str) -> web.Application:
    service = web.Application(middlewares=[_authorize])
    service[KEY], service[LOCK] = key, asyncio.Lock()
    service.add_routes(routes)
    return service


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    slicer_key = os.environ.get("SLICER_KEY", "").strip()
    if len(slicer_key) < MIN_KEY:
        sys.exit(f"SLICER_KEY is missing or shorter than {MIN_KEY} characters")
    if not Path(slicer.BAMBU_STUDIO).exists():
        sys.exit("the slicer service needs an x86-64 (amd64) computer")
    log.info("BamFlow slicer service %s started", VERSION)
    web.run_app(create_service(slicer_key), port=PORT, access_log=None)
