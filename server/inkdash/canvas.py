"""Drawing surface handed to widgets.

Widgets draw in 8-bit grayscale. The X4 panel shows four tones (black, dark
gray, light gray, white), so a Canvas works in one of two modes:

  levels = (0, 85, 170, 255)  4-gray (default): anti-aliased text, photos dithered
                              across the four tones, flat grays drawn solid
  levels = None               1-bit: aliased text, black/white dithering, gray
                              drawn as patterns (faster refreshes on the device)

Either way every pixel is already one of the panel's tones when the frame is
packed, because photos and gray fills are quantised as they are drawn and text
edges are snapped to the nearest tone at the end.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFont, ImageOps

FONT_DIR = Path(__file__).parent / "fonts"
BLACK, WHITE = 0, 255

_FONT_FILES = {
    ("sans", "light", False): "Inter_300Light.ttf",
    ("sans", "regular", False): "Inter_400Regular.ttf",
    ("sans", "medium", False): "Inter_500Medium.ttf",
    ("sans", "bold", False): "Inter_700Bold.ttf",
    ("serif", "regular", False): "Literata_400Regular.ttf",
    ("serif", "regular", True): "Literata_400Regular_Italic.ttf",
    ("serif", "bold", False): "Literata_600SemiBold.ttf",
}

# 4x4 Bayer matrix, used for flat gray fills.
_BAYER = [[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]]


@lru_cache(maxsize=256)
def font(size: int, family: str = "sans", weight: str = "regular", italic: bool = False) -> ImageFont.FreeTypeFont:
    key = (family, weight, italic)
    name = _FONT_FILES.get(key) or _FONT_FILES.get((family, weight, False)) or _FONT_FILES[(family, "regular", False)]
    custom = Path("/config/fonts") / f"{family}-{weight}{'-italic' if italic else ''}.ttf"
    path = custom if custom.exists() else FONT_DIR / name
    return ImageFont.truetype(str(path), max(6, int(size)))


@lru_cache(maxsize=1)
def _mdi_map() -> dict[str, int]:
    return json.loads((FONT_DIR / "mdi.json").read_text())


@lru_cache(maxsize=64)
def _mdi_font(size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONT_DIR / "mdi.ttf"), max(6, int(size)))


def icon_exists(name: str) -> bool:
    return name.removeprefix("mdi:") in _mdi_map()


@lru_cache(maxsize=17)
def _gray_tile(level16: int) -> Image.Image:
    tile = Image.new("L", (4, 4), WHITE)
    px = tile.load()
    for y in range(4):
        for x in range(4):
            if _BAYER[y][x] < level16:
                px[x, y] = BLACK
    return tile


GRAY4 = (0, 85, 170, 255)


def quantize(img: Image.Image, levels, dither_it: bool) -> Image.Image:
    """8-bit gray -> only the given tone values (Floyd-Steinberg if dither_it)."""
    pal = Image.new("P", (1, 1))
    flat = []
    for v in levels:
        flat += [v, v, v]
    flat += flat[-3:] * (256 - len(levels))
    pal.putpalette(flat)
    q = img.convert("RGB").quantize(palette=pal, dither=Image.Dither.FLOYDSTEINBERG if dither_it else Image.Dither.NONE)
    return q.convert("L")


def nearest(img: Image.Image, levels) -> Image.Image:
    """Snap every pixel to the nearest tone (no dithering): used for text edges."""
    lut = [min(levels, key=lambda t: abs(t - v)) for v in range(256)]
    return img.point(lut)


def dither(img: Image.Image, contrast: float = 1.15, brightness: float = 1.05, gamma: float = 1.0,
           levels=None) -> Image.Image:
    """Photo -> e-paper tones (Floyd-Steinberg), tuned a little brighter for e-paper.
    levels=None gives pure black/white."""
    g = ImageOps.exif_transpose(img).convert("L")
    if gamma != 1.0:
        g = g.point(lambda v: int(255 * ((v / 255) ** gamma)))
    g = ImageOps.autocontrast(g, cutoff=1)
    g = ImageEnhance.Contrast(g).enhance(contrast)
    g = ImageEnhance.Brightness(g).enhance(brightness)
    if levels:
        return quantize(g, levels, True)
    return g.convert("1", dither=Image.Dither.FLOYDSTEINBERG).convert("L")


class Canvas:
    """A widget's drawing area. (0, 0) is the widget's top-left corner."""

    def __init__(self, width: int, height: int, levels=GRAY4):
        self.w, self.h = int(width), int(height)
        self.levels = tuple(levels) if levels else None
        self.img = Image.new("L", (self.w, self.h), WHITE)
        self.draw = ImageDraw.Draw(self.img)
        # 4-gray: anti-aliased glyphs (edges land on the gray tones); 1-bit: crisp aliased glyphs
        self.draw.fontmode = "L" if self.levels else "1"

    @property
    def gray4(self) -> bool:
        return self.levels is not None

    def sub(self, width: int, height: int) -> "Canvas":
        """A new canvas in the same color mode (for widgets composing pieces)."""
        return Canvas(width, height, self.levels)

    # ---- text ---------------------------------------------------------------
    def font(self, size, family="sans", weight="regular", italic=False):
        return font(int(size), family, weight, italic)

    def measure(self, s: str, size, family="sans", weight="regular", italic=False) -> tuple[int, int]:
        l, t, r, b = self.draw.textbbox((0, 0), s, font=self.font(size, family, weight, italic), anchor="ls")
        return r - l, b - t

    def text(self, xy, s, size=20, family="sans", weight="regular", italic=False, anchor="la", fill=BLACK,
             max_width: int | None = None):
        """Single line. anchor uses Pillow's codes: l/m/r + a(top)/m/s(baseline)/d."""
        s = str(s)
        f = self.font(size, family, weight, italic)
        if max_width:
            s = self.ellipsize(s, f, max_width)
        self.draw.text(xy, s, font=f, anchor=anchor, fill=fill)
        return self.draw.textbbox(xy, s, font=f, anchor=anchor)

    def fit_size(self, s: str, max_width: float, max_size: float, min_size: float = 10, family="sans",
                 weight="regular", italic=False) -> int:
        """Largest font size (<= max_size) at which s fits on one line in max_width."""
        size = int(max_size)
        while size > min_size and self.draw.textlength(str(s), font=self.font(size, family, weight, italic)) > max_width:
            size -= 1
        return size

    def ellipsize(self, s: str, f, max_width: int) -> str:
        if self.draw.textlength(s, font=f) <= max_width:
            return s
        while s and self.draw.textlength(s + "…", font=f) > max_width:
            s = s[:-1]
        return s.rstrip() + "…"

    def wrap(self, s: str, f, max_width: int) -> list[str]:
        lines: list[str] = []
        for para in str(s).split("\n"):
            words, line = para.split(), ""
            for w in words:
                trial = f"{line} {w}".strip()
                if self.draw.textlength(trial, font=f) <= max_width or not line:
                    line = trial
                else:
                    lines.append(line)
                    line = w
            lines.append(line)
        return lines

    def text_box(self, box, s, max_size=40, min_size=12, family="sans", weight="regular", italic=False,
                 align="left", valign="top", line_spacing=1.25, fill=BLACK) -> int:
        """Wrap and shrink text until it fits box=(x, y, w, h). Returns the size used.
        At min_size it truncates with an ellipsis instead of overflowing."""
        x, y, w, h = (int(v) for v in box)  # areas from the grid can be fractional
        size = int(max_size)
        while True:
            f = self.font(size, family, weight, italic)
            lines = self.wrap(s, f, w)
            lh = int(size * line_spacing)
            if len(lines) * lh <= h or size <= min_size:
                break
            size = max(min_size, int(size * 0.92))
        max_lines = max(1, h // lh)
        if len(lines) > max_lines:
            lines = lines[:max_lines]
            lines[-1] = self.ellipsize(lines[-1] + " …", f, w)
        total = len(lines) * lh
        ty = y + {"top": 0, "middle": (h - total) // 2, "bottom": h - total}[valign]
        for ln in lines:
            tx = x + {"left": 0, "center": (w - self.draw.textlength(ln, font=f)) // 2,
                      "right": w - self.draw.textlength(ln, font=f)}[align]
            # baseline sits at ~0.8 of the line box
            self.draw.text((tx, ty + int(lh * 0.8)), ln, font=f, anchor="ls", fill=fill)
            ty += lh
        return size

    # ---- icons --------------------------------------------------------------
    def icon(self, name: str, xy, size=32, anchor="mm", fill=BLACK) -> bool:
        """Any Material Design Icon by name ("weather-rainy", "mdi:thermometer")."""
        cp = _mdi_map().get(str(name).removeprefix("mdi:"))
        if cp is None:
            cp = _mdi_map()["help-circle-outline"]
        self.draw.text(xy, chr(cp), font=_mdi_font(int(size)), anchor=anchor, fill=fill)
        return True

    # ---- shapes -------------------------------------------------------------
    def rect(self, box, outline=BLACK, fill=None, width=1, radius=0):
        x, y, w, h = box
        if radius:
            self.draw.rounded_rectangle((x, y, x + w - 1, y + h - 1), radius=radius, outline=outline, fill=fill,
                                        width=width)
        else:
            self.draw.rectangle((x, y, x + w - 1, y + h - 1), outline=outline, fill=fill, width=width)

    def line(self, xy, width=1, fill=BLACK):
        self.draw.line(xy, fill=fill, width=width)

    def hline(self, y, x0=0, x1=None, width=1, dotted=False):
        x1 = self.w if x1 is None else x1
        if dotted:
            for x in range(int(x0), int(x1), 4):
                self.draw.point((x, y), fill=BLACK)
        else:
            self.draw.line((x0, y, x1, y), fill=BLACK, width=width)

    def gray(self, box, level: float, radius=0):
        """Fill box with gray: level 0 = white .. 1 = black. Solid when the
        panel has that tone, otherwise an ordered dither of the two nearest."""
        x, y, w, h = (int(v) for v in box)
        if w <= 0 or h <= 0:
            return
        if self.levels:
            tile = self._tone_tile(255 * (1 - max(0.0, min(1.0, level))))
        else:
            tile = _gray_tile(max(0, min(16, round(level * 16))))
        patch = Image.new("L", (w, h))
        for ty in range(0, h, 4):
            for tx in range(0, w, 4):
                patch.paste(tile, (tx, ty))
        # align the pattern to the canvas grid so neighbouring cells match
        if radius:
            mask = Image.new("L", (w, h), 0)
            ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, fill=255)
            self.img.paste(patch, (x, y), mask)
        else:
            self.img.paste(patch, (x, y))

    def _tone_tile(self, v: float) -> Image.Image:
        lv = sorted(self.levels)
        for t in lv:
            if abs(t - v) <= 6:
                return Image.new("L", (4, 4), t)
        lo = max([t for t in lv if t <= v], default=lv[0])
        hi = min([t for t in lv if t >= v], default=lv[-1])
        frac = (v - lo) / (hi - lo) if hi != lo else 0  # share of the lighter tone
        n = round(frac * 16)
        tile = Image.new("L", (4, 4), lo)
        px = tile.load()
        for yy in range(4):
            for xx in range(4):
                if _BAYER[yy][xx] < n:
                    px[xx, yy] = hi
        return tile

    # ---- images -------------------------------------------------------------
    def image(self, img: Image.Image, box, fit="contain", align="center", dither_it=True, valign="middle",
              **dither_args):
        """Place a photo in box=(x, y, w, h). fit: contain | cover. Returns the box used."""
        x, y, w, h = (int(v) for v in box)
        img = ImageOps.exif_transpose(img)
        if img.mode in ("RGBA", "LA", "P"):
            bg = Image.new("RGB", img.size, (255, 255, 255))
            rgba = img.convert("RGBA")
            bg.paste(rgba, mask=rgba.split()[-1])
            img = bg
        if fit == "cover":
            img = ImageOps.fit(img, (w, h), Image.Resampling.LANCZOS)
        else:
            img = img.copy()
            img.thumbnail((w, h), Image.Resampling.LANCZOS)
        if dither_it:
            out = dither(img, levels=self.levels, **dither_args)
        elif self.levels:
            out = quantize(ImageOps.autocontrast(img.convert("L"), cutoff=1), self.levels, False)
        else:
            out = img.convert("L")
        ox = x + {"left": 0, "center": (w - out.width) // 2, "right": w - out.width}[align]
        oy = y + {"top": 0, "middle": (h - out.height) // 2, "bottom": h - out.height}[valign]
        self.img.paste(out, (ox, oy))
        return ox, oy, out.width, out.height

    def paste(self, other: "Canvas", xy):
        self.img.paste(other.img, (int(xy[0]), int(xy[1])))

    # ---- helpers for widgets ------------------------------------------------
    def error(self, title: str, message: str):
        self.rect((2, 2, self.w - 4, self.h - 4), width=1, radius=6)
        self.icon("alert-circle-outline", (16, 16), size=min(28, self.h // 3), anchor="la")
        self.text((52, 18), title, size=min(18, max(11, self.h // 6)), weight="bold", max_width=self.w - 64)
        self.text_box((16, 48, self.w - 32, max(10, self.h - 60)), message, max_size=14, min_size=10)
