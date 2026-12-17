"""Example inkdash plugin.

Files in /config/plugins are loaded live: save the file and the widget appears
in the widget list of the YAML editor and can be used in any dashboard (`type: countdown`). Files
starting with "_" (like this one) are ignored; copy it to countdown.py to try it.

Need an extra Python package? Add it to /config/requirements.txt and restart
the container once; it is installed into /config/pylib and kept.
"""
from datetime import date

from inkdash import Widget, register, register_source

# Optional: a card on the Data sources tab with an on/off switch, secrets,
# settings and a template. Without it the widget is always available, or you
# can add it to a source of your own on the Data sources tab.
register_source({
    "id": "countdown",
    "name": "Countdown",
    "icon": "calendar-clock",
    "description": "Days until a date you care about.",
    "widgets": ["countdown"],
    # "secrets": [{"name": "my_api_key", "label": "API key", "help": "…", "secret": True}],
    "templates": {"countdown": {
        "name": "Countdown", "description": "One big number.", "grid": [1, 1],
        "widgets": [{"type": "countdown", "area": [0, 0, 1, 1]}],
    }},
})


@register
class Countdown(Widget):
    name = "countdown"
    title = "Countdown"
    description = "Days until a date."
    options = {
        "date": {"default": "2027-01-01", "help": "YYYY-MM-DD"},
        "label": {"default": "New Year", "help": "What you are counting down to."},
    }
    ttl = 3600  # seconds; fetch() results are cached this long

    async def fetch(self, ctx):
        # Network calls go here (ctx.http.json / ctx.http.bytes, ctx.secret("name"),
        # ctx.state("namespace") for data that must survive restarts).
        return (date.fromisoformat(self.opts["date"]) - ctx.now.date()).days

    def draw(self, c, data, ctx):
        # c is a Canvas the size of this widget's box: c.w x c.h pixels.
        c.icon("calendar-star", (c.h / 2, c.h / 2), size=c.h * 0.7)
        c.text((c.h + 10, c.h * 0.55), f"{data} days", size=c.h * 0.42, weight="bold", anchor="ls")
        c.text((c.h + 10, c.h * 0.62), self.opts["label"], size=c.h * 0.22, anchor="la")
