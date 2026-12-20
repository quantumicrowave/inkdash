"""Photos from Immich: a photo list (one or more albums, made on the Photos tab), each photo
labelled with where and when it was taken (from its EXIF data)."""
from __future__ import annotations

from .. import art as artlib
from .. import photos
from ..plugins import Widget, register


def the_list(ctx, lid: str) -> dict:
    lists = ctx.cfg.photo_lists or {}
    if not lists:
        raise ValueError("make a photo list on the Photos tab")
    return lists.get(lid) or next(iter(lists.values()))  # deleted: the first list


@register
class Immich(Widget):
    name = "immich"
    side = ("previous", "next")
    side_help = "previous / next photo"
    rotates = "continuous"
    title = "Immich photos"
    description = "Photos from a photo list of Immich albums, labelled with where and when they were taken."
    options = {
        "list": {"default": "", "help": "Photo list id (from the Photos tab)."},
        "dither": {"default": "floyd", "help": "floyd | atkinson | ordered | none"},
    }
    secrets = ["immich_url", "immich_key"]
    ttl = 1800

    def cache_key(self, ctx):
        lst = the_list(ctx, self.opts["list"])
        return f"{ctx.page}:{sorted(lst.items())}"

    def page_count(self, data):
        return data.get("count")

    def item_id(self, data):
        return str((data.get("asset") or {}).get("id") or "")

    async def fetch(self, ctx):
        lst = the_list(ctx, self.opts["list"])
        assets = await photos.list_assets(ctx.cfg, ctx.http, lst)
        if not assets:
            raise ValueError("no photos in this list: add an album with photos on the Photos tab")
        asset = assets[ctx.page % len(assets)]
        raw = await photos.picture(ctx.cfg, ctx.http, asset["id"])
        return {"asset": {"id": asset["id"]}, "label": photos.label(asset), "raw": raw, "count": len(assets),
                "fit": lst.get("fit", "contain"), "caption": lst.get("caption", True)}

    def draw(self, c, data, ctx):
        item = {"fit": data["fit"], "dither": self.opts["dither"], "caption": "auto", "adjust": {"autocontrast": True}}
        img = artlib.render_item(data["raw"], data["label"], item, c.w, c.h, c.levels, caption=data["caption"])
        c.img.paste(img, (0, 0))
