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
    can_hide = True  # a side button can leave a photo out of its list
    side_help = "previous / next photo"
    rotates = "continuous"
    title = "Immich photos"
    description = "Photos from a photo list of Immich albums, labelled with where and when they were taken."
    options = {
        "list": {"default": "", "help": "Photo list id (from the Photos tab)."},
    }
    secrets = ["immich_url", "immich_key"]
    ttl = 1800

    def cache_key(self, ctx):
        lst = the_list(ctx, self.opts["list"])
        day = ctx.now.date().isoformat() if lst.get("source") == "on-this-day" else ""
        return f"{ctx.page}:{day}:{sorted(lst.items(), key=str)}"

    def page_count(self, data):
        return data.get("count")

    def item_id(self, data):
        return str((data.get("asset") or {}).get("id") or "")

    async def fetch(self, ctx):
        lst = the_list(ctx, self.opts["list"])
        assets = await photos.list_assets(ctx.cfg, ctx.http, lst, today=ctx.now.date())
        if not assets:
            raise ValueError("no photos taken on this day in earlier years" if lst.get("source") == "on-this-day"
                             else "no photos in this list: add an album with photos on the Photos tab")
        asset = assets[ctx.page % len(assets)]
        raw = await photos.picture(ctx.cfg, ctx.http, asset["id"])
        return {"asset": {"id": asset["id"]}, "label": photos.meta_for(lst, asset), "raw": raw, "count": len(assets),
                "item": photos.item_for(lst, asset["id"])}

    def draw(self, c, data, ctx):
        img = artlib.render_item(data["raw"], data["label"], data["item"], c.w, c.h, c.levels, caption=True)
        c.img.paste(img, (0, 0))
