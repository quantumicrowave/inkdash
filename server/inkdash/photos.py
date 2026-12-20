"""Immich: the connection, its albums, and photo lists (one or more albums played as one).

Photos are copied to the server (/config/data/immich, preview size) the first time they are
shown, so the X4's frames never wait on Immich; copies unused for a month are deleted.
"""
from __future__ import annotations

import random
import time
from datetime import datetime

import httpx

from . import art as artlib
from .config import DATA_DIR

STORE = DATA_DIR / "immich"
PAGE = 1000


def connection(cfg) -> tuple[str, dict]:
    url, key = (cfg.secret("immich_url") or "").strip().rstrip("/"), cfg.secret("immich_key")
    if not url or not key:
        raise ValueError("connect Immich first: its address and an API key, on the Connections tab")
    if not url.startswith(("http://", "https://")):
        url = "http://" + url
    if not url.endswith("/api"):
        url += "/api"
    return url, {"x-api-key": key, "Accept": "application/json"}


def explain(e: Exception, url: str) -> str:
    """What went wrong talking to Immich, in words."""
    if isinstance(e, httpx.HTTPStatusError):
        code = e.response.status_code
        if code == 401:
            return "Immich refused the API key"
        if code == 403:
            return "the API key lacks a permission: give it album.read, asset.read and asset.view"
        if code == 404:
            return f"no Immich at {url}: check the address"
        return f"Immich answered HTTP {code}"
    if isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout)):
        return (f"can't reach {url.removesuffix('/api')}. From inside Docker use the Immich container's name on a "
                "network both containers share (immich_server in Immich's compose file), or the server's LAN "
                "address and port")
    if isinstance(e, httpx.TimeoutException):
        return "Immich took too long to answer"
    return str(e) or type(e).__name__


async def check(cfg, http) -> dict:
    """{ok, error}: whether the address answers and the key can read albums."""
    try:
        url, headers = connection(cfg)
    except ValueError as e:
        return {"ok": False, "error": str(e), "set": False}
    try:
        await http.json(f"{url}/server/ping", headers=headers)
        n = len(await http.json(f"{url}/albums", headers=headers) or [])
        return {"ok": True, "error": "", "set": True, "albums": n}
    except Exception as e:
        return {"ok": False, "error": explain(e, url), "set": True}


async def albums(cfg, http) -> list[dict]:
    url, headers = connection(cfg)
    try:
        own = await http.json(f"{url}/albums", headers=headers, ttl=120) or []
        shared = await http.json(f"{url}/albums", params={"shared": "true"}, headers=headers, ttl=120) or []
    except Exception as e:
        raise ValueError(explain(e, url))
    seen, out = set(), []
    for a in own + shared:
        if a.get("id") in seen:
            continue
        seen.add(a.get("id"))
        out.append({"id": a.get("id"), "name": a.get("albumName") or "Album", "count": a.get("assetCount", 0),
                    "cover": a.get("albumThumbnailAssetId")})
    return sorted(out, key=lambda a: a["name"].lower())


async def album_assets(cfg, http, album: str, ttl: float = 900) -> list[dict]:
    """An album's photos. Immich 3 lists them through the metadata search; older
    versions in the album itself."""
    url, headers = connection(cfg)
    out, page = [], 1
    try:
        while page:
            r = await http.json(f"{url}/search/metadata", method="POST", headers=headers, ttl=ttl,
                                body={"albumIds": [album], "type": "IMAGE", "withExif": True, "page": page, "size": PAGE})
            a = (r or {}).get("assets") or {}
            out += a.get("items") or []
            page = int(a["nextPage"]) if a.get("nextPage") and len(out) < 20000 else 0
        if out:
            return out
    except httpx.HTTPStatusError as e:
        if e.response.status_code not in (400, 404):
            raise ValueError(explain(e, url))
    except Exception as e:
        raise ValueError(explain(e, url))
    try:  # Immich before 3: the album carries its assets
        a = await http.json(f"{url}/albums/{album}", params={"withoutAssets": "false"}, headers=headers, ttl=ttl)
    except Exception as e:
        raise ValueError(explain(e, url))
    return [x for x in (a or {}).get("assets") or [] if x.get("type") == "IMAGE" and not x.get("isTrashed")]


def taken(x: dict) -> str:
    return (x.get("exifInfo") or {}).get("dateTimeOriginal") or x.get("localDateTime") or x.get("fileCreatedAt") or ""


async def list_assets(cfg, http, lst: dict, include_hidden: bool = False) -> list[dict]:
    """A photo list's photos in the order it plays them (hidden ones left out unless asked)."""
    seen, assets = set(), []
    for album in lst.get("albums") or []:
        for x in await album_assets(cfg, http, album):
            if x.get("id") and x["id"] not in seen:
                seen.add(x["id"])
                assets.append(x)
    order = lst.get("order", "shuffle")
    if order == "newest":
        assets.sort(key=taken, reverse=True)
    elif order == "oldest":
        assets.sort(key=taken)
    else:
        assets.sort(key=lambda x: x["id"])
        random.Random(",".join(lst.get("albums") or [])).shuffle(assets)
    hidden = set(lst.get("hidden") or [])
    if include_hidden:
        return [x | {"_hidden": x["id"] in hidden} for x in assets]
    return [x for x in assets if x["id"] not in hidden]


def label(asset: dict) -> dict:
    ex = asset.get("exifInfo") or {}
    where = ", ".join(x for x in (ex.get("city"), ex.get("country")) if x)
    try:
        when = datetime.fromisoformat(taken(asset).replace("Z", "+00:00")).strftime("%B %Y")
    except ValueError:
        when = ""
    return {"title": where or when or "", "artist": "", "date": when if where else "", "museum": ""}


async def picture(cfg, http, asset_id: str) -> bytes:
    """The photo at preview size, from the copy on the server (fetched once)."""
    STORE.mkdir(parents=True, exist_ok=True)
    p = STORE / f"{asset_id}.jpg"
    if p.exists():
        p.touch()
        return p.read_bytes()
    url, headers = connection(cfg)
    try:
        raw = await http.bytes(f"{url}/assets/{asset_id}/thumbnail?size=preview", headers=headers | {"Accept": "*/*"},
                               ttl=60)
    except Exception as e:
        raise ValueError(explain(e, url))
    artlib.check_image(raw)
    p.write_bytes(raw)
    prune()
    return raw


_pruned = [0.0]


def prune(days: int = 30) -> None:
    if time.time() - _pruned[0] < 86400:
        return
    _pruned[0] = time.time()
    cutoff = time.time() - days * 86400
    for p in STORE.glob("*.jpg"):
        if p.stat().st_mtime < cutoff:
            p.unlink(missing_ok=True)
