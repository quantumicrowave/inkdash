"""Artwork widget: a collection (built and tuned on the Art tab), a folder of
your own images, or a museum search."""
from __future__ import annotations

import random
import time

from .. import art as artlib
from ..plugins import Widget, register


@register
class Art(Widget):
    name = "art"
    side_buttons = "previous / next artwork in the collection"
    title = "Artwork"
    description = ("Shows one artwork at a time from a collection you build on the Art tab (with per-artwork "
                   "crop, rotation, tone adjustments and dithering), a folder in /config/art, or a museum search. "
                   "The museum label goes beside the picture when there's room, otherwise under it. It changes "
                   "on its own (daily / hourly / every N minutes); the side buttons skip ahead or back.")
    options = {
        "collection": {"default": "favourites", "help": "Collection id from the Art tab."},
        "source": {"default": "collection", "help": "collection | folder | aic_search | met_search | cma_search"},
        "query": {"default": "", "help": "For *_search sources."},
        "folder": {"default": "", "help": "For folder: subfolder of /config/art (empty = all)."},
        "rotate": {"default": "daily", "help": "daily | hourly | refresh | <minutes>"},
        "order": {"default": "shuffle", "help": "shuffle (stable per cycle) | sequential"},
        "caption": {"default": True, "type": "bool", "help": "Show the museum label (items can override)."},
        "dither": {"default": "floyd", "help": "Default for items without their own: floyd | atkinson | ordered | none"},
    }
    ttl = 1800

    def _bucket(self, ctx) -> int:
        rot = str(self.opts["rotate"])
        if rot == "daily":
            return ctx.now.toordinal()
        if rot == "hourly":
            return ctx.now.toordinal() * 24 + ctx.now.hour
        if rot.isdigit():
            return int(time.time() // (int(rot) * 60))
        return int(time.time() // 60)

    def cache_key(self, ctx):
        return f"{ctx.page}:{self._bucket(ctx)}:{ctx.absolute}"

    def page_count(self, data):
        return data.get("count")

    def current_item(self, data):
        return int(data.get("current") or 0)

    async def _items(self, ctx) -> list[dict]:
        src = self.opts["source"]
        if src == "folder":
            sub = self.opts["folder"].strip("/")
            return [{"ref": f"file:{f}"} for f in artlib.folder_files()
                    if not sub or f.startswith(sub + "/")]
        if src.endswith("_search"):
            res = await artlib.search(ctx.http, src.split("_")[0], self.opts["query"] or "landscape")
            return [{"ref": r["ref"]} for r in res]
        col = (ctx.cfg.collections or {}).get(self.opts["collection"]) or {}
        return list(col.get("items") or [])

    async def fetch(self, ctx):
        items = await self._items(ctx)
        if not items:
            raise ValueError(f"collection '{self.opts['collection']}' is empty or missing: add artworks on the Art tab"
                             if self.opts["source"] == "collection" else "no artworks found")
        n = len(items)
        order = list(range(n))
        bucket = self._bucket(ctx)
        if self.opts["order"] == "shuffle":
            random.Random(n).shuffle(order)
        # synced to the X4: item k is the collection's k-th artwork; the rotation picks the current one
        current = order[bucket % n] if ctx.absolute else 0
        last_err = None
        for attempt in range(min(6, n)):  # skip entries that fail to load
            k = (ctx.page + attempt) % n if ctx.absolute else order[(bucket + ctx.page + attempt) % n]
            item = items[k]
            try:
                meta, raw = await artlib.resolve_image(ctx.http, item["ref"])
                return {"item": item, "meta": meta, "raw": raw, "count": n if ctx.absolute else None,
                        "current": current}
            except Exception as e:
                last_err = e
        raise last_err  # type: ignore[misc]

    def draw(self, c, data, ctx):
        item = dict(data["item"])
        item.setdefault("dither", self.opts["dither"])
        img = artlib.render_item(data["raw"], data["meta"], item, c.w, c.h, c.levels, caption=self.opts["caption"])
        c.img.paste(img, (0, 0))
