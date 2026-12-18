"""Small general-purpose widgets."""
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
