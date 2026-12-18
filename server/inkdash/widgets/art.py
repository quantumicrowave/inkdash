"""Artwork widget: a collection from the art library (Art tab)."""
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
    description = ("One artwork at a time from a collection on the Art tab, with its crop, tones and dithering, "
                   "and its label beside or under the picture. The day timeline moves it on.")
    options = {
        "collection": {"default": "classics", "help": "Collection id from the Art tab, or all."},
        "order": {"default": "shuffle", "help": "shuffle (a fixed shuffle) | sequential"},
        "caption": {"default": True, "type": "bool", "help": "Show the label (artworks can turn it off)."},
        "dither": {"default": "floyd", "help": "For artworks without their own: floyd | atkinson | ordered | none"},
    }
    ttl = 1800

    def cache_key(self, ctx):
        return str(ctx.page)

    def page_count(self, data):
        return data.get("count")

    def item_id(self, data):
        return str((data.get("item") or {}).get("id") or "")

    def _items(self, ctx) -> list[dict]:
        arts = ctx.cfg.art.get("artworks") or {}
        cid = self.opts["collection"]
        ids = list(arts) if cid == "all" else ((ctx.cfg.collections.get(cid) or {}).get("items") or [])
        return [arts[i] | {"id": i} for i in ids if i in arts]

    async def fetch(self, ctx):
        items = self._items(ctx)
        if not items:
            cid = self.opts["collection"]
            raise ValueError(f"the collection '{cid}' is empty: add artworks to it on the Art tab"
                             if cid == "all" or cid in ctx.cfg.collections else
                             f"there is no collection '{cid}' any more: choose one in this dashboard's settings")
        n = len(items)
        order = list(range(n))
        if self.opts["order"] == "shuffle":
            random.Random(n).shuffle(order)
        last_err = None
        for attempt in range(min(6, n)):  # skip artworks whose picture is missing
            item = items[order[(ctx.page + attempt) % n]]
            try:
                meta, raw = artlib.load(item)
                return {"item": item, "meta": meta, "raw": raw, "count": n}
            except Exception as e:
                last_err = e
        raise last_err  # type: ignore[misc]

    def draw(self, c, data, ctx):
        item = dict(data["item"])
        item.setdefault("dither", self.opts["dither"])
        img = artlib.render_item(data["raw"], data["meta"], item, c.w, c.h, c.levels, caption=self.opts["caption"])
        c.img.paste(img, (0, 0))
