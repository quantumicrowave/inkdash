"""Photos from an Immich album. At each refresh the album's photos are copied to the server
(/config/data/immich, preview size), so the X4's frames never wait on Immich; photos taken
out of the album are deleted again. Each is shown like an artwork, labelled with where and
when it was taken (from its EXIF data)."""
from __future__ import annotations

import random
from datetime import datetime

from .. import art as artlib
from ..config import DATA_DIR
from ..plugins import Widget, register

STORE = DATA_DIR / "immich"


def connection(ctx) -> tuple[str, dict]:
    url, key = ctx.secret("immich_url").rstrip("/"), ctx.secret("immich_key")
    if not url or not key:
        raise ValueError("connect Immich first: its address and an API key, on the Connections tab")
    if not url.endswith("/api"):
        url += "/api"
    return url, {"x-api-key": key, "Accept": "application/json"}


async def albums(http, url: str, headers: dict) -> list[dict]:
    r = await http.json(f"{url}/albums", headers=headers, ttl=300) or []
    shared = await http.json(f"{url}/albums", params={"shared": "true"}, headers=headers, ttl=300) or []
    seen, out = set(), []
    for a in r + shared:
        if a.get("id") in seen:
            continue
        seen.add(a.get("id"))
        out.append({"id": a.get("id"), "name": a.get("albumName") or "Album", "count": a.get("assetCount", 0)})
    return sorted(out, key=lambda a: a["name"].lower())


def label(asset: dict) -> dict:
    ex = asset.get("exifInfo") or {}
    where = ", ".join(x for x in (ex.get("city"), ex.get("country")) if x)
    when = ex.get("dateTimeOriginal") or asset.get("localDateTime") or asset.get("fileCreatedAt") or ""
    try:
        when = datetime.fromisoformat(when.replace("Z", "+00:00")).strftime("%B %Y")
    except ValueError:
        when = ""
    return {"title": where or when or "", "artist": "", "date": when if where else "", "museum": ""}


@register
class Immich(Widget):
    name = "immich"
    side = ("previous", "next")
    side_help = "previous / next photo in the album"
    rotates = "continuous"
    title = "Immich album"
    description = "Photos from an Immich album, labelled with where and when they were taken."
    options = {
        "album": {"default": "", "help": "Album id (picked from your Immich albums in the dashboard's settings)."},
        "order": {"default": "shuffle", "help": "shuffle | newest | oldest"},
        "fit": {"default": "contain", "help": "contain (the whole photo) | cover (fill the screen)"},
        "caption": {"default": True, "type": "bool", "help": "Where and when it was taken."},
        "dither": {"default": "floyd", "help": "floyd | atkinson | ordered | none"},
    }
    secrets = ["immich_url", "immich_key"]
    ttl = 1800

    def cache_key(self, ctx):
        return str(ctx.page)

    def page_count(self, data):
        return data.get("count")

    def item_id(self, data):
        return str((data.get("asset") or {}).get("id") or "")

    async def _album(self, ctx) -> list[dict]:
        url, headers = connection(ctx)
        if not self.opts["album"]:
            raise ValueError("choose an album in the dashboard's settings")
        a = await ctx.http.json(f"{url}/albums/{self.opts['album']}", params={"withoutAssets": "false"},
                                headers=headers, ttl=self.ttl)
        assets = [x for x in (a or {}).get("assets") or [] if x.get("type") == "IMAGE" and not x.get("isTrashed")]
        key = lambda x: (x.get("exifInfo") or {}).get("dateTimeOriginal") or x.get("fileCreatedAt") or ""
        if self.opts["order"] == "newest":
            assets.sort(key=key, reverse=True)
        elif self.opts["order"] == "oldest":
            assets.sort(key=key)
        else:
            assets.sort(key=lambda x: x.get("id", ""))
            random.Random(self.opts["album"]).shuffle(assets)
        # keep the album's photos on the server; drop the ones taken out of it
        STORE.mkdir(parents=True, exist_ok=True)
        ids = {x["id"] for x in assets}
        for p in STORE.glob(f"{self.opts['album'][:8]}-*.jpg"):
            if p.stem.split("-", 1)[1] not in ids:
                p.unlink(missing_ok=True)
        return assets

    async def fetch(self, ctx):
        assets = await self._album(ctx)
        if not assets:
            raise ValueError("that album has no photos")
        url, headers = connection(ctx)
        n = len(assets)
        asset = assets[ctx.page % n]
        p = STORE / f"{self.opts['album'][:8]}-{asset['id']}.jpg"
        if not p.exists():
            raw = await ctx.http.bytes(f"{url}/assets/{asset['id']}/thumbnail?size=preview",
                                       headers=headers | {"Accept": "*/*"}, ttl=60)
            artlib.check_image(raw)
            p.write_bytes(raw)
        return {"asset": {"id": asset["id"]}, "label": label(asset), "raw": p.read_bytes(), "count": n}

    def draw(self, c, data, ctx):
        item = {"fit": self.opts["fit"], "dither": self.opts["dither"], "caption": "auto",
                "adjust": {"autocontrast": True}}
        img = artlib.render_item(data["raw"], data["label"], item, c.w, c.h, c.levels, caption=self.opts["caption"])
        c.img.paste(img, (0, 0))
