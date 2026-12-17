"""Small general-purpose widgets."""
import io

from PIL import Image

from ..plugins import Widget, register


@register
class Text(Widget):
    name = "text"
    title = "Text"
    description = "Static text, auto-sized to the box. Handy for notes, a motto, or labels."
    options = {
        "text": {"default": "", "help": "Use \\n for line breaks."},
        "max_size": {"default": 36, "type": "int"},
        "min_size": {"default": 11, "type": "int"},
        "family": {"default": "sans", "help": "sans | serif"},
        "weight": {"default": "regular", "help": "light | regular | medium | bold"},
        "italic": {"default": False, "type": "bool"},
        "align": {"default": "left", "help": "left | center | right"},
        "valign": {"default": "middle", "help": "top | middle | bottom"},
        "icon": {"default": "", "help": "Optional MDI icon on the left."},
    }
    ttl = 86400

    def draw(self, c, data, ctx):
        x = 0
        if self.opts["icon"]:
            s = min(c.h * 0.8, 48)
            c.icon(self.opts["icon"], (s / 2, c.h / 2), size=s)
            x = s + 10
        c.text_box((x, 0, c.w - x, c.h), self.opts["text"], max_size=self.opts["max_size"],
                   min_size=self.opts["min_size"], family=self.opts["family"], weight=self.opts["weight"],
                   italic=self.opts["italic"], align=self.opts["align"], valign=self.opts["valign"])


@register
class Divider(Widget):
    name = "divider"
    title = "Divider"
    description = "A horizontal rule across the box (solid or dotted)."
    options = {"dotted": {"default": False, "type": "bool"}, "width": {"default": 1, "type": "int"}}
    ttl = 86400

    def draw(self, c, data, ctx):
        c.hline(c.h // 2, 0, c.w, width=int(self.opts["width"]), dotted=bool(self.opts["dotted"]))


@register
class ImageURL(Widget):
    name = "image_url"
    title = "Image from URL"
    description = "Any image on the web or your LAN (camera snapshot, chart PNG…), dithered for e-paper."
    options = {
        "url": {"default": "", "help": "http(s) URL of a PNG/JPEG."},
        "fit": {"default": "contain", "help": "contain | cover"},
        "dither": {"default": True, "type": "bool", "help": "Off for line art and charts (thresholded instead)."},
        "refresh_minutes": {"default": 30, "type": "int"},
    }

    @property
    def ttl(self):  # type: ignore[override]
        return int(self.opts.get("refresh_minutes") or 30) * 60

    async def fetch(self, ctx):
        if not self.opts["url"]:
            raise ValueError("set the `url` option")
        return await ctx.http.bytes(self.opts["url"], ttl=max(30, self.ttl - 5))

    def draw(self, c, data, ctx):
        c.image(Image.open(io.BytesIO(data)), (0, 0, c.w, c.h), fit=self.opts["fit"], dither_it=self.opts["dither"])


@register
class DeviceStatus(Widget):
    name = "device_status"
    title = "Device status"
    description = "Battery, WiFi signal and firmware of the X4, as reported on its last request."
    ttl = 86400

    def draw(self, c, data, ctx):
        d = ctx.device
        rows = [
            ("battery", f"{d.get('battery', '?')}%  ({d.get('mv', '?')} mV)"),
            ("wifi", f"{d.get('rssi', '?')} dBm"),
            ("chip", f"firmware {d.get('fw', '?')}"),
            ("clock-outline", f"last seen {d.get('last_seen_local', 'never')}"),
        ]
        lh = min(c.h / len(rows), 34)
        for i, (ic, txt) in enumerate(rows):
            y = i * lh + lh / 2
            c.icon(ic, (lh * 0.4, y), size=lh * 0.6)
            c.text((lh, y), txt, size=lh * 0.42, anchor="lm", max_width=c.w - lh)
