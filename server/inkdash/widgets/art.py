"""Artworks: your own collection, museum searches (Art Institute of Chicago, the
Met; both free and keyless, public-domain images), or a folder of images."""
from __future__ import annotations

import io
import random
from datetime import date
from pathlib import Path

from PIL import Image

from ..config import ART_DIR
from ..plugins import Widget, register

AIC = "https://api.artic.edu/api/v1"
MET = "https://collectionapi.metmuseum.org/public/collection/v1"
AIC_HEADERS = {"AIC-User-Agent": "inkdash (personal e-paper dashboard)"}
IMG_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff"}


async def aic_item(ctx, art_id) -> dict:
    r = await ctx.http.json(f"{AIC}/artworks/{art_id}", params={
        "fields": "id,title,artist_title,artist_display,date_display,image_id"}, headers=AIC_HEADERS, ttl=30 * 86400)
    d = r["data"]
    if not d.get("image_id"):
        raise ValueError(f"AIC {art_id} has no image")
    return {"title": d.get("title"), "artist": d.get("artist_title") or (d.get("artist_display") or "").split("\n")[0],
            "date": d.get("date_display"),
            "image": f"https://www.artic.edu/iiif/2/{d['image_id']}/full/843,/0/default.jpg"}


async def met_item(ctx, obj_id) -> dict:
    d = await ctx.http.json(f"{MET}/objects/{obj_id}", ttl=30 * 86400)
    img = d.get("primaryImage") or d.get("primaryImageSmall")
    if not img:
        raise ValueError(f"Met {obj_id} has no public image")
    return {"title": d.get("title"), "artist": d.get("artistDisplayName"), "date": d.get("objectDate"), "image": img}


def folder_items(sub: str = "") -> list[str]:
    root = ART_DIR / sub if sub else ART_DIR
    return sorted(str(p.relative_to(ART_DIR)) for p in root.rglob("*") if p.suffix.lower() in IMG_EXT)


def file_item(rel: str) -> dict:
    p = ART_DIR / rel
    meta = {"title": p.stem.replace("_", " ").replace("-", " "), "artist": "", "date": ""}
    side = p.with_suffix(".txt")
    if side.exists():  # optional sidecar: line 1 title, line 2 artist, line 3 date
        lines = [l.strip() for l in side.read_text(encoding="utf-8").splitlines()] + ["", "", ""]
        meta = {"title": lines[0] or meta["title"], "artist": lines[1], "date": lines[2]}
    return meta | {"file": str(p)}


@register
class Art(Widget):
    name = "art"
    title = "Artwork"
    description = ("A different artwork every day (or every refresh). Build a collection from Art Institute of "
                   "Chicago / Met ids, your own images in /config/art, or let a museum search pick. Side buttons "
                   "browse. Images are dithered for e-paper.")
    options = {
        "source": {"default": "collection", "help": "collection | folder | aic_search | met_search"},
        "items": {"default": ["aic:27992", "aic:28560", "aic:16568", "aic:14598", "aic:20684", "aic:16571",
                              "aic:64818", "aic:111436", "met:436535", "met:45434", "met:437980", "met:438817"],
                  "type": "list",
                  "help": "For collection: 'aic:<id>', 'met:<id>', 'file:<name in /config/art>' or an image URL."},
        "query": {"default": "impressionism", "help": "For *_search sources."},
        "folder": {"default": "", "help": "For folder: subfolder of /config/art (empty = all)."},
        "rotate": {"default": "daily", "help": "daily | hourly | refresh"},
        "fit": {"default": "contain", "help": "contain (whole picture) | cover (fill, cropped)"},
        "caption": {"default": True, "type": "bool"},
        "shuffle": {"default": True, "type": "bool", "help": "Random order (stable per day) instead of list order."},
        "contrast": {"default": 1.15, "type": "float", "help": "Dithering contrast boost."},
        "prefer": {"default": "any", "help": "any | portrait | landscape: skip artworks of the other shape."},
    }
    ttl = 3600

    def cache_key(self, ctx):
        rot = self.opts["rotate"]
        stamp = ctx.now.strftime("%Y%m%d") if rot == "daily" else ctx.now.strftime("%Y%m%d%H") \
            if rot == "hourly" else ctx.now.strftime("%Y%m%d%H%M")
        return f"{ctx.page}:{stamp}"

    async def _candidates(self, ctx) -> list[str]:
        src = self.opts["source"]
        if src == "folder":
            return [f"file:{f}" for f in folder_items(self.opts["folder"])]
        if src == "aic_search":
            r = await ctx.http.json(f"{AIC}/artworks/search", params={
                "q": self.opts["query"], "query[term][is_public_domain]": "true", "limit": 100,
                "fields": "id,image_id"}, headers=AIC_HEADERS, ttl=7 * 86400)
            return [f"aic:{d['id']}" for d in r.get("data", []) if d.get("image_id")]
        if src == "met_search":
            r = await ctx.http.json(f"{MET}/search", params={"q": self.opts["query"], "hasImages": "true"},
                                    ttl=7 * 86400)
            return [f"met:{i}" for i in (r.get("objectIDs") or [])[:150]]
        return [str(i) for i in self.opts["items"] or []]

    async def _resolve(self, ctx, ref: str) -> dict:
        if ref.startswith("aic:"):
            return await aic_item(ctx, ref[4:])
        if ref.startswith("met:"):
            return await met_item(ctx, ref[4:])
        if ref.startswith("file:"):
            return file_item(ref[5:])
        return {"title": "", "artist": "", "date": "", "image": ref}

    async def fetch(self, ctx):
        refs = await self._candidates(ctx)
        if not refs:
            raise ValueError("no artworks: add items, images in /config/art, or change the query")
        order = list(range(len(refs)))
        stamp = self.cache_key(ctx).split(":", 1)[1]
        if self.opts["shuffle"]:
            random.Random("art" + str(len(refs))).shuffle(order)
        base = (date.today().toordinal() if self.opts["rotate"] == "daily" else int(stamp[-6:] or 0))
        last_err: Exception | None = None
        fallback = None
        prefer = self.opts["prefer"]
        for attempt in range(min(8, len(refs))):  # skip unusable or wrongly-shaped entries
            i = (base + ctx.page + attempt) % len(refs)
            try:
                meta = await self._resolve(ctx, refs[order[i]])
                raw = Path(meta["file"]).read_bytes() if "file" in meta else await ctx.http.bytes(meta["image"])
                w, h = Image.open(io.BytesIO(raw)).size
                item = {"meta": meta | {"ref": refs[order[i]]}, "image": raw, "count": len(refs)}
                if prefer == "any" or (prefer == "portrait") == (h >= w):
                    return item
                fallback = fallback or item
            except Exception as e:
                last_err = e
        if fallback:
            return fallback
        raise last_err or ValueError("no usable artwork")

    def draw(self, c, data, ctx):
        img = Image.open(io.BytesIO(data["image"]))
        meta = data["meta"]
        cap_h = 50 if self.opts["caption"] and c.h > 200 else 0
        x, y, w, h = c.image(img, (0, 0, c.w, c.h - cap_h), fit=self.opts["fit"],
                             contrast=float(self.opts["contrast"]))
        if cap_h:
            # c.image centres the picture in the space above the caption, so a
            # caption placed right under it keeps the pair centred.
            cy = y + h + 10
            title = meta.get("title") or ""
            sub = ", ".join(s for s in (meta.get("artist"), meta.get("date")) if s)
            c.text((x, cy), title, size=17, family="serif", italic=True, max_width=c.w - x)
            c.text((x, cy + 24), sub, size=13, max_width=c.w - x)
