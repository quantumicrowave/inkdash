"""Artwork widget: a collection (built and tuned on the Art tab) or a folder of your own images."""
from __future__ import annotations

import random

from .. import art as artlib
from ..plugins import Widget, register


@register
class Art(Widget):
    name = "art"
    side = ("previous", "next")
    side_help = "previous / next artwork in the collection"
    rotates = "continuous"
    title = "Artwork"
    description = ("Shows one artwork at a time from a collection you build on the Art tab (with per-artwork "
                   "crop, rotation, tone adjustments and dithering), or a folder of your own images in /config/art. "
                   "The museum label goes beside the picture when there's room, otherwise under it. The day "
                   "timeline moves it on to the next artwork.")
    options = {
        "collection": {"default": "classics", "help": "Collection id from the Art tab."},
        "source": {"default": "collection", "help": "collection | folder"},
        "folder": {"default": "", "help": "For folder: subfolder of /config/art (empty = all)."},
        "order": {"default": "shuffle", "help": "shuffle (a fixed shuffle) | sequential"},
        "caption": {"default": True, "type": "bool", "help": "Show the museum label (items can override)."},
        "dither": {"default": "floyd", "help": "Default for items without their own: floyd | atkinson | ordered | none"},
    }
    ttl = 1800

    def cache_key(self, ctx):
        return str(ctx.page)

    def page_count(self, data):
        return data.get("count")

    def item_id(self, data):
        return str((data.get("item") or {}).get("ref") or "")

    def _items(self, ctx) -> list[dict]:
        if self.opts["source"] == "folder":
            sub = self.opts["folder"].strip("/")
            return [{"ref": f"file:{f}"} for f in artlib.folder_files()
                    if not sub or f.startswith(sub + "/")]
        col = (ctx.cfg.collections or {}).get(self.opts["collection"]) or {}
        return list(col.get("items") or [])

    async def fetch(self, ctx):
        items = self._items(ctx)
        if not items:
            raise ValueError((f"the collection '{self.opts['collection']}' is empty: add pictures to it under "
                              "Data sources > Art" if self.opts["collection"] in (ctx.cfg.collections or {}) else
                              f"there is no collection '{self.opts['collection']}' any more: choose one in this "
                              "dashboard's settings")
                             if self.opts["source"] == "collection" else "no images in that folder")
        n = len(items)
        order = list(range(n))
        if self.opts["order"] == "shuffle":
            random.Random(n).shuffle(order)
        last_err = None
        for attempt in range(min(6, n)):  # skip entries that fail to load
            item = items[order[(ctx.page + attempt) % n]]
            try:
                meta, raw = await artlib.resolve_image(ctx.http, item["ref"])
                return {"item": item, "meta": meta, "raw": raw, "count": n}
            except Exception as e:
                last_err = e
        raise last_err  # type: ignore[misc]

    def draw(self, c, data, ctx):
        item = dict(data["item"])
        item.setdefault("dither", self.opts["dither"])
        img = artlib.render_item(data["raw"], data["meta"], item, c.w, c.h, c.levels, caption=self.opts["caption"])
        c.img.paste(img, (0, 0))
