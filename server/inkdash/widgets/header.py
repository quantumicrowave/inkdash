from ..plugins import Widget, register


def battery_icon(pct: int | None) -> str:
    if pct is None:
        return "battery-unknown"
    if pct >= 95:
        return "battery"
    if pct < 5:
        return "battery-outline"
    return f"battery-{max(10, min(90, round(pct / 10) * 10))}"


@register
class Header(Widget):
    name = "header"
    title = "Header"
    description = "Today's date, an optional title (defaults to your location) and the X4's battery."
    options = {
        "title": {"default": "", "help": "Text shown under the date (defaults to the location name)."},
        "date_format": {"default": "%A", "help": "strftime format of the big line."},
        "sub_format": {"default": "%-d %B", "help": "strftime format of the small line."},
        "show_battery": {"default": True, "type": "bool"},
        "show_updated": {"default": False, "type": "bool", "help": "Show the time this frame was rendered."},
    }
    ttl = 3600

    def draw(self, c, data, ctx):
        now = ctx.now
        names = (ctx.locale.get("days"), ctx.locale.get("months"))
        line1 = _fmt(now, self.opts["date_format"], *names)
        line2 = _fmt(now, self.opts["sub_format"], *names)
        title = self.opts["title"] or ctx.location.get("name", "")
        if c.w > c.h * 7:  # a thin strip (landscape): everything on one line
            self._strip(c, ctx, line1, line2, title)
            return
        big = min(c.h * 0.62, 46)
        c.text((0, c.h * 0.55), line1, size=big, weight="bold", anchor="ls", max_width=c.w * 0.62)
        sub = " · ".join(s for s in (line2, title) if s)
        c.text((0, c.h - 2), sub, size=max(12, big * 0.38), anchor="ld", max_width=c.w * 0.7)

        right = c.w
        if self.opts["show_battery"]:
            pct = ctx.device.get("battery")
            c.icon(battery_icon(pct), (right, c.h * 0.32), size=min(30, c.h * 0.45), anchor="rm")
            if pct is not None:
                c.text((right - 30, c.h * 0.32), f"{pct}%", size=13, anchor="rm")
        if self.opts["show_updated"]:
            c.text((right, c.h - 2), now.strftime("%H:%M"), size=13, anchor="rd")


    def _strip(self, c, ctx, line1, line2, title):
        mid = c.h / 2
        big = min(c.h * 0.72, 40)
        bb = c.text((0, mid), line1, size=big, weight="bold", anchor="lm")
        sub = " · ".join(s for s in (line2, title) if s)
        c.text((bb[2] + 14, mid + big * 0.06), sub, size=max(13, big * 0.48), anchor="lm",
               max_width=c.w * 0.55)
        x = c.w
        if self.opts["show_updated"]:
            bb = c.text((x, mid), ctx.now.strftime("%H:%M"), size=max(12, big * 0.4), anchor="rm")
            x = bb[0] - 16
        if self.opts["show_battery"]:
            pct = ctx.device.get("battery")
            bb = c.icon(battery_icon(pct), (x, mid), size=min(28, c.h * 0.7), anchor="rm")
            if pct is not None:
                c.text((x - min(28, c.h * 0.7) - 2, mid), f"{pct}%", size=13, anchor="rm")


def _fmt(dt, fmt: str, days=None, months=None) -> str:
    """strftime with optional translated day/month names from `locale:` in config."""
    if days and "%A" in fmt:
        fmt = fmt.replace("%A", days[dt.weekday()])
    if months and "%B" in fmt:
        fmt = fmt.replace("%B", months[dt.month - 1])
    try:
        return dt.strftime(fmt)
    except ValueError:  # %-d is not portable
        return dt.strftime(fmt.replace("%-", "%"))
