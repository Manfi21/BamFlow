"""Bambu cloud account: login (password, email code, 2FA), synced slicer presets, MakerWorld downloads."""

import json
import logging
import os
import re
from collections.abc import Callable
from pathlib import Path

import aiohttp

from . import files

# shortcut: preset list version as used by ha-bambulab; update if the cloud starts filtering by slicer version
# Can be overridden via BAMBU_SLICER_VERSION env var
SLICER_VERSION = os.environ.get("BAMBU_SLICER_VERSION", "1.10.0.89")
HEADERS = {"User-Agent": "ha_slicer_app", "Content-Type": "application/json"}
MAX_TAGS = 20
MAKERWORLD_SORT = ("", "downloadCount", "likeCount", "newUploads")
TIMEOUT = aiohttp.ClientTimeout(total=60)
log = logging.getLogger(__name__)


class CloudError(Exception):
    pass


class BambuCloud:
    def __init__(self, store: Path, shared: Callable[[], dict] = dict):
        """shared returns the login of ha-bambulab ({} if there is none)."""
        self.store = store
        self.shared = shared
        self.state = self._load()
        self.rejected: set[str] = set()  # expired tokens
        self.pending: dict = {}  # login step waiting for a code

    def _load(self) -> dict:
        """Saved login; without a readable one the user logs in again."""
        if not self.store.exists():
            return {}
        try:
            state = json.loads(self.store.read_text())
            if isinstance(state, dict) and state.get("token"):
                return state
            reason = "no login in it"
        except (OSError, ValueError) as err:
            reason = str(err)
        log.warning("%s unreadable, please log in again: %s", self.store.name, reason)
        return {}

    @property
    def account(self) -> dict:
        """Own login if there is one, else the login of ha-bambulab; without logins rejected by the cloud."""
        return next((a for a in (self.state, self.shared()) if a and a["token"] not in self.rejected), {})

    @property
    def logged_in(self) -> bool:
        return bool(self.account.get("token"))

    def _api(self, region: str | None = None) -> str:
        return "https://api.bambulab.cn" if (region or self.account.get("region")) == "china" else "https://api.bambulab.com"

    def _web(self, region: str) -> str:
        return "https://bambulab.cn" if region == "china" else "https://bambulab.com"

    def _save(self, token: str, region: str, email: str) -> None:
        self.state = {"token": token, "region": region, "email": email}
        tmp = self.store.with_suffix(".tmp")  # a crash while writing must not damage the login
        tmp.touch(mode=0o600)
        tmp.write_text(json.dumps(self.state))
        tmp.replace(self.store)
        self.pending = {}
        self.rejected.clear()

    def logout(self) -> None:
        self.state = {}
        self.store.unlink(missing_ok=True)

    async def _request(self, method: str, url: str, **kwargs) -> dict:
        headers = dict(HEADERS)
        token = self.account.get("token")
        if token:
            headers["Authorization"] = f"Bearer {token}"
        async with aiohttp.ClientSession(timeout=TIMEOUT) as s, s.request(method, url, headers=headers, **kwargs) as r:
            text = await r.text()
            if r.status == 401 and token:
                self.rejected.add(token)
                raise CloudError("Bambu cloud token rejected, please log in again")
            if r.status == 429:
                raise CloudError("too many requests to the Bambu cloud, try again in a minute")
            if r.status >= 400:
                hint = " (blocked by Cloudflare)" if "cloudflare" in text.lower() else ""
                raise CloudError(f"{method} {url}: HTTP {r.status}{hint} {text[:200]}")
            return json.loads(text) if text else {}

    # --- login -------------------------------------------------------------------------------------------------

    async def login(self, email: str, password: str, region: str) -> str:
        """Returns "ok", "code" (email code sent) or "tfa" (authenticator code required).

        Without password a code is sent: accounts made with Google, Apple or Facebook have none.
        """
        if not password:
            return await self._send_code(email, region)
        url = f"{self._api(region)}/v1/user-service/user/login"
        data = await self._post_login(url, {"account": email, "password": password})
        if data.get("accessToken"):
            self._save(data["accessToken"], region, email)
            return "ok"
        if data.get("loginType") == "verifyCode":
            return await self._send_code(email, region)
        if data.get("loginType") == "tfa":
            self.pending = {"step": "tfa", "email": email, "region": region, "tfaKey": data.get("tfaKey", "")}
            return "tfa"
        raise CloudError(f"login failed: {data.get('message') or data}")

    async def _send_code(self, email: str, region: str) -> str:
        await self._post_login(f"{self._api(region)}/v1/user-service/user/sendemail/code",
                               {"email": email, "type": "codeLogin"})
        self.pending = {"step": "code", "email": email, "region": region}
        return "code"

    async def submit_code(self, code: str) -> str:
        p = self.pending
        if p.get("step") == "code":
            data = await self._post_login(f"{self._api(p['region'])}/v1/user-service/user/login",
                                          {"account": p["email"], "code": code})
            if not data.get("accessToken"):
                raise CloudError(f"code rejected: {data.get('message') or data}")
            self._save(data["accessToken"], p["region"], p["email"])
            return "ok"
        if p.get("step") == "tfa":
            web = self._web(p["region"])
            async with aiohttp.ClientSession(timeout=TIMEOUT) as s:
                async with s.get(f"{web}/api/csrf", headers=HEADERS) as r:
                    csrf = r.cookies.get("bbl_csrf_token")
                if not csrf:
                    raise CloudError("2FA: no CSRF token received")
                headers = dict(HEADERS, **{"x-bbl-csrf-token": csrf.value})
                async with s.post(f"{web}/api/sign-in/tfa", headers=headers,
                                  json={"tfaKey": p["tfaKey"], "tfaCode": code}) as r:
                    token = r.cookies.get("token")
                    if r.status >= 400 or not token:
                        raise CloudError(f"2FA code rejected: HTTP {r.status}")
            self._save(token.value, p["region"], p["email"])
            return "ok"
        raise CloudError("no login in progress")

    async def _post_login(self, url: str, body: dict) -> dict:
        async with aiohttp.ClientSession(timeout=TIMEOUT) as s, s.post(url, headers=HEADERS, json=body) as r:
            text = await r.text()
            if r.status >= 400:
                raise CloudError(f"login: HTTP {r.status} {text[:200]}")
            return json.loads(text) if text else {}

    # --- synced presets ----------------------------------------------------------------------------------------

    async def presets(self) -> dict[str, list[dict]]:
        """User presets per cloud group ("printer", "print", "filament"): [{setting_id, name, ...}]."""
        data = await self._request("GET", f"{self._api()}/v1/iot-service/api/slicer/setting",
                                   params={"version": SLICER_VERSION, "public": "false"})
        return {group: (data.get(group) or {}).get("private", []) for group in ("printer", "print", "filament")}

    async def preset(self, setting_id: str) -> dict:
        """Preset settings (inherits + changed keys) with its name."""
        data = await self._request("GET", f"{self._api()}/v1/iot-service/api/slicer/setting/{setting_id}")
        setting = dict(data.get("setting") or {})
        setting.setdefault("name", data.get("name", setting_id))
        return setting

    async def preset_chain(self, setting_id: str, group: str) -> tuple[dict, dict]:
        """Preset plus user presets it inherits from (name -> settings), for presets based on user presets."""
        preset = await self.preset(setting_id)
        by_name = {p["name"]: p["setting_id"] for p in (await self.presets())[group]}
        user, parent = {}, preset.get("inherits")
        while parent in by_name and parent not in user:
            user[parent] = await self.preset(by_name[parent])
            parent = user[parent].get("inherits")
        return preset, user

    # --- MakerWorld --------------------------------------------------------------------------------------------

    async def makerworld_search(self, query: str, offset: int, sort: str = "") -> dict:
        """Models by text or "#tag"; works without login. The website itself cannot be embedded (X-Frame-Options)."""
        if query.startswith("#"):
            query = f"tag: {query.replace('#', ' ').strip()}"  # as the website does; without the space it is a text search
        return _designs(await self._makerworld("search-service/select/design2", offset, sort, keyword=query))

    async def makerworld_uploads(self, uid: int, offset: int, sort: str = "") -> dict:
        """All models a user has published, newest first by default."""
        return _designs(await self._makerworld(f"design-service/published/{uid}/design", offset, sort))

    async def makerworld_users(self, name: str, offset: int) -> dict:
        data = await self._makerworld("search-service/search/user", offset, keyword=name)
        return {"total": data.get("total", 0), "hits": [
            {"uid": u["uid"], "name": u.get("name", ""), "handle": u.get("handle", ""), "avatar": u.get("avatar", ""),
             "models": (u.get("MWCount") or {}).get("designCount", 0), "followers": u.get("fanCount", 0)}
            for u in data.get("hits") or []]}

    async def _makerworld(self, path: str, offset: int, sort: str = "", **params) -> dict:
        if sort not in MAKERWORLD_SORT:
            raise CloudError("unknown sort order")
        if sort:
            params["orderBy"] = sort
        return await self._request("GET", f"{self._api()}/v1/{path}", params=dict(params, limit=24, offset=offset))

    async def makerworld_favorites(self, offset: int) -> dict:
        """Favorite models of the logged-in user."""
        self._require_login()
        uid = (await self._request("GET", f"{self._api()}/v1/design-user-service/my/preference"))["uid"]
        return _designs(await self._request("GET", f"{self._api()}/v1/design-service/favorites/designs/{uid}",
                                            params={"limit": 24, "offset": offset}))

    async def filaments(self) -> list[dict]:
        """Spools of the filament library (BambuStudio Filament Manager)."""
        self._require_login()
        data = await self._request("GET", f"{self._api()}/v1/design-user-service/my/filament/v2")
        return [{"vendor": f.get("filamentVendor") or "", "name": f.get("filamentName") or f.get("filamentType") or "",
                 "type": f.get("filamentType") or "", "filament_id": f.get("filamentId") or "",
                 "color": (f.get("color") or "")[:7].upper(), "net_g": f.get("netWeight") or 0,
                 "total_g": f.get("totalNetWeight") or 0, "note": f.get("note") or ""}
                for f in data.get("hits") or []]

    def _require_login(self) -> None:
        if not self.logged_in:
            raise CloudError("needs a Bambu account login")

    async def makerworld_model(self, design_id: int) -> dict:
        """Author, tags and print profiles of a model, most printed first."""
        design = await self._request("GET", f"{self._api()}/v1/design-service/design/{design_id}")
        creator = design.get("designCreator") or {}
        author = creator.get("uid")
        # Many authors repeat a tag in several spellings; "&" is a broken entity.
        tags: dict[str, str] = {}
        for tag in design.get("tags") or []:
            if "&" not in tag:
                tags.setdefault(tag.lower(), tag)
        profiles = sorted(design.get("instances") or [], key=lambda i: -(i.get("printCount") or 0))
        profiles = [{"creator": (i.get("instanceCreator") or {}).get("name", ""),
                 "by_author": author is not None and (i.get("instanceCreator") or {}).get("uid") == author,
                 "prints": i.get("printCount") or 0, "downloads": i.get("downloadCount") or 0,
                 "ratings": i.get("ratingCount") or 0,
                 "rating": round((i.get("ratingScoreTotal") or 0) / i["ratingCount"], 1) if i.get("ratingCount") else None,
                 "profile_id": i.get("profileId"), "title": i.get("title", ""), "cover": i.get("cover", ""),
                 "weight_g": i.get("weight", 0), "prediction_s": i.get("prediction", 0),
                 "materials": i.get("materialCnt", 0)} for i in profiles]
        return {"uid": author, "creator": creator.get("name", ""), "tags": list(tags.values())[:MAX_TAGS], "profiles": profiles}

    async def makerworld_download(self, url: str, dest_dir: Path, on_progress: Callable[[int], None]) -> Path:
        """Download the 3MF of a MakerWorld model URL (print profile from #profileId-..., else the default)."""
        m = re.search(r"/models/(\d+)", url)
        if not m:
            raise CloudError("not a MakerWorld model URL (expected .../models/<id>...)")
        profile = re.search(r"profileId-(\d+)", url)
        design = await self._request("GET", f"{self._api()}/v1/design-service/design/{m.group(1)}")
        instances = design.get("instances") or []
        if not instances:
            raise CloudError("model has no print profiles")
        instance = next((i for i in instances if profile and str(i.get("profileId")) == profile.group(1)), None)
        if profile and not instance:
            raise CloudError("print profile of the URL not found in this model")
        instance = instance or next((i for i in instances if i["id"] == design.get("defaultInstanceId")), instances[0])
        dl_url = f"{self._api()}/v1/design-service/instance/{instance['id']}/f3mf?type=download"
        name = re.sub(r"[^\w.-]+", "_", design.get("title") or m.group(1))[:80] + ".3mf"
        dest = dest_dir / name
        headers = dict(HEADERS, Authorization=f"Bearer {self.account.get('token', '')}")
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=600)) as s:
            async with s.get(dl_url, headers=headers) as r:
                if r.status >= 400:
                    raise CloudError(f"MakerWorld download: HTTP {r.status} {(await r.text())[:200]}")
                if r.content_type == "application/json":
                    # Some API versions return a signed URL instead of the file.
                    signed = (await r.json()).get("url")
                    if not signed:
                        raise CloudError("MakerWorld download: no file URL in response")
                    async with s.get(signed) as r2:
                        r2.raise_for_status()
                        await _save_body(r2, dest, on_progress)
                else:
                    await _save_body(r, dest, on_progress)
        return dest


async def _save_body(r: aiohttp.ClientResponse, dest: Path, on_progress: Callable[[int], None]) -> None:
    files.check_size(r.content_length or 0)
    files.check_space(dest.parent, r.content_length or 0)
    done = 0
    with dest.open("wb") as f:
        async for chunk in r.content.iter_chunked(1 << 18):
            f.write(chunk)
            done += len(chunk)
            files.check_size(done)
            if r.content_length:
                on_progress(min(100, done * 100 // r.content_length))


def _designs(data: dict) -> dict:
    return {"total": data.get("total", 0), "hits": [
        {"id": h["id"], "title": h.get("title", ""), "cover": h.get("cover") or h.get("coverUrl") or "",
         "creator": (h.get("designCreator") or {}).get("name", ""), "downloads": h.get("downloadCount", 0)}
        for h in data.get("hits") or []]}


def spool_warnings(needed_g: dict, trays: list[dict], spools: list[dict]) -> list[str]:
    """Trays (slot -> needed grams) for which no matching spool of the library holds enough filament.

    shortcut: spools match by filament id and color, not by RFID; with several equal spools the fullest one counts.
    """
    result = []
    for tray in trays:
        need = needed_g.get(tray["slot"], 0)
        match = [s["net_g"] for s in spools
                 if s["filament_id"] == tray["filament_id"] and s["color"] == tray["color"].upper()]
        if need and match and need > max(match):
            result.append(f"{tray['label']}: {need:.0f} g needed, {max(match):.0f} g left on the spool")
    return result
