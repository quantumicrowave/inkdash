"""Photos from Immich, each labelled with where and when it was taken (from its EXIF data): a
photo list (one or more albums, made on the Photos tab), or today's photos from earlier years."""
from __future__ import annotations

from .. import art as artlib
from .. import photos
from ..config import ON_THIS_DAY
from ..plugins import Widget, midnights, register


def the_list(ctx, lid: str) -> dict:
    lists = ctx.cfg.album_lists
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
    title = "Photo albums"
    description = "Photos from a photo list of Immich albums, labelled with where and when they were taken."
    options = {
        "list": {"default": "", "help": "Photo list id (from the Photos tab)."},
    }
    secrets = ["immich_url", "immich_key"]
    ttl = 1800
    def photo_list(self, ctx) -> dict:
        return the_list(ctx, self.opts["list"])

    def nothing(self, ctx) -> dict:
        raise ValueError("no photos in this list: add an album with photos on the Photos tab")

    def cache_key(self, ctx):
        return f"{ctx.page}:{sorted(self.photo_list(ctx).items(), key=str)}"

    def page_count(self, data):
        return data.get("count")

    def item_id(self, data):
        return str((data.get("asset") or {}).get("id") or "")

    async def fetch(self, ctx):
        lst = self.photo_list(ctx)
        assets = await photos.list_assets(ctx.cfg, ctx.http, lst, today=ctx.now.date())
        if not assets:
            return self.nothing(ctx)
        asset = assets[ctx.page % len(assets)]
        raw = await photos.picture(ctx.cfg, ctx.http, asset["id"])
        return {"asset": {"id": asset["id"]}, "label": photos.meta_for(lst, asset), "raw": raw, "count": len(assets),
                "item": photos.item_for(lst, asset["id"])}

    def draw(self, c, data, ctx):
        img = artlib.render_item(data["raw"], data["label"], data["item"], c.w, c.h, c.levels, caption=True)
        c.img.paste(img, (0, 0))


@register
class OnThisDay(Immich):
    name = "on_this_day"
    title = "On this day"
    description = "Photos taken today in earlier years, from the whole Immich library."
    options = {}
    ahead_fetch = True  # tomorrow's photos are on the X4 before midnight

    def stamp(self, ctx):
        return ctx.now.date().isoformat()

    def changes(self, start, end):
        return midnights(start, end)

    def photo_list(self, ctx) -> dict:
        return (ctx.cfg.photo_lists or {}).get(ON_THIS_DAY) or {"source": ON_THIS_DAY}

    def cache_key(self, ctx):
        return f"{ctx.now.date().isoformat()}:{super().cache_key(ctx)}"

    def nothing(self, ctx) -> dict:
        return {"asset": None, "count": 0, "day": ctx.now.strftime("%A %-d %B")}

    def draw(self, c, data, ctx):
        if data.get("asset"):
            return super().draw(c, data, ctx)
        # no photos is an ordinary day, not a fault: a quiet page, like the finished Daily Review
        cx, cy, soft = c.w / 2, c.h / 2, 85 if c.gray4 else 0
        c.icon("image-outline", (cx, cy - 62), size=64, anchor="mm", fill=soft)
        c.text((cx, cy + 12), "No photos from this day", size=min(42, c.w * 0.07), family="serif", anchor="mm")
        c.text((cx, cy + 56), data["day"], size=17, anchor="mm", fill=soft)
