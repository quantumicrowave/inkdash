"""Artworks: your own pictures, prepared and dithered for the e-paper panel.

The art library (/config/art/library.yaml) is one pool of artworks and the collections
that play them:

  artworks:
    the-great-wave:
      file: examples/the-great-wave.jpg     # a picture in /config/art
      title: The Great Wave off Kanagawa
      artist: Katsushika Hokusai
      year: ca. 1830–32
      place: The Metropolitan Museum of Art, New York
      crop: [left, top, right, bottom]      # fractions of the picture (0..1)
      rotate: 0 | 90 | 180 | 270
      fit: contain | cover
      dither: floyd | atkinson | ordered | none
      adjust: {brightness, contrast, gamma, sharpness, filter, autocontrast}
      caption: auto | side | below | none
  collections:
    classics: {name: Default, items: [the-great-wave, ...]}

Pictures come from uploads, from a direct link the server downloads once (both kept in
/config/art/uploads), or from the public-domain examples inkdash ships with.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
from collections import OrderedDict
from pathlib import Path
from urllib.parse import unquote, urlparse

import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageOps

from .canvas import font as get_font
from .config import ART_DIR

IMG_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff"}
UPLOADS = ART_DIR / "uploads"
MAX_DOWNLOAD = 40 * 1024 * 1024
UA = "inkdash (https://github.com/quantumicrowave/inkdash; self-hosted e-paper dashboard)"

FILTERS = {  # red, green, blue weights for color -> gray, like B&W photography filters
    "none": (0.299, 0.587, 0.114), "red": (0.70, 0.25, 0.05), "orange": (0.55, 0.38, 0.07),
    "yellow": (0.45, 0.47, 0.08), "green": (0.25, 0.65, 0.10), "blue": (0.15, 0.25, 0.60),
}
DEFAULT_ADJUST = {"brightness": 1.05, "contrast": 1.1, "gamma": 1.0, "sharpness": 1.2, "filter": "none",
                  "autocontrast": True}


def picture_path(file: str) -> Path:
    p = (ART_DIR / file).resolve()
    if ART_DIR.resolve() not in p.parents or not p.exists():
        raise ValueError(f"the picture {file} is missing from /config/art")
    return p


def meta_of(a: dict) -> dict:
    """An artwork's label: title (else its file name), artist, year, where it is."""
    title = a.get("title") or Path(a.get("file", "")).stem.replace("_", " ").replace("-", " ").capitalize()
    return {"title": title, "artist": a.get("artist", ""), "date": a.get("year", ""), "museum": a.get("place", "")}


def load(a: dict) -> tuple[dict, bytes]:
    raw = picture_path(a["file"]).read_bytes()
    check_image(raw)
    return meta_of(a), raw


def check_image(raw: bytes) -> None:
    try:
        Image.open(io.BytesIO(raw)).verify()
    except Exception:
        raise ValueError("not a picture inkdash can read (JPEG, PNG, WebP, GIF, BMP or TIFF)")


def _free_name(name: str) -> Path:
    stem, ext = Path(name).stem or "picture", Path(name).suffix.lower()
    stem = re.sub(r"[^A-Za-z0-9._ -]", "_", stem)[:70].strip() or "picture"
    if ext not in IMG_EXT:
        ext = ".jpg"
    UPLOADS.mkdir(parents=True, exist_ok=True)
    p, n = UPLOADS / f"{stem}{ext}", 2
    while p.exists():
        p, n = UPLOADS / f"{stem}-{n}{ext}", n + 1
    return p


def store_upload(name: str, data: bytes) -> str:
    """A picture from your computer: kept in /config/art/uploads. Returns its file."""
    check_image(data)
    p = _free_name(name)
    p.write_bytes(data)
    return f"uploads/{p.name}"


async def download(client, url: str) -> str:
    """A picture from a direct link, downloaded once into /config/art/uploads."""
    u = urlparse(url.strip())
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ValueError("give a direct link to a picture, starting with http:// or https://")
    async with client.stream("GET", url.strip(), headers={"User-Agent": UA}, follow_redirects=True,
                             timeout=60) as r:
        if r.status_code >= 400:
            raise ValueError(f"{u.hostname} answered {r.status_code}")
        ctype = r.headers.get("content-type", "")
        if ctype and not ctype.startswith(("image/", "application/octet-stream")):
            raise ValueError(f"that link is a web page ({ctype.split(';')[0]}), not a picture: "
                             "open the picture itself and copy its address")
        data = bytearray()
        async for chunk in r.aiter_bytes():
            data += chunk
            if len(data) > MAX_DOWNLOAD:
                raise ValueError("that picture is over 40 MB")
    name = unquote(Path(u.path).name) or "picture.jpg"
    if Path(name).suffix.lower() not in IMG_EXT:
        name += ".jpg"
    return store_upload(name, bytes(data))


def prune_uploads(artworks: dict) -> int:
    """Uploaded or downloaded pictures that no artwork uses any more are deleted."""
    used = {a.get("file") for a in (artworks or {}).values()}
    n = 0
    for p in UPLOADS.glob("*") if UPLOADS.exists() else []:
        if p.suffix.lower() in IMG_EXT and f"uploads/{p.name}" not in used:
            p.unlink(missing_ok=True)
            n += 1
    return n


def thumbnail(raw: bytes, size: int = 360) -> bytes:
    im = Image.open(io.BytesIO(raw))
    im = ImageOps.exif_transpose(im).convert("RGB")
    im.thumbnail((size, size))
    b = io.BytesIO()
    im.save(b, "JPEG", quality=82)
    return b.getvalue()


def as_jpeg(raw: bytes, maxdim: int) -> bytes:
    return thumbnail(raw, maxdim)


# ---- dithering ------------------------------------------------------------------------
_BAYER8 = np.array([
    [0, 32, 8, 40, 2, 34, 10, 42], [48, 16, 56, 24, 50, 18, 58, 26], [12, 44, 4, 36, 14, 46, 6, 38],
    [60, 28, 52, 20, 62, 30, 54, 22], [3, 35, 11, 43, 1, 33, 9, 41], [51, 19, 59, 27, 49, 17, 57, 25],
    [15, 47, 7, 39, 13, 45, 5, 37], [63, 31, 55, 23, 61, 29, 53, 21]], dtype=np.float32) / 64 + 1 / 128


def _levels(levels) -> np.ndarray:
    return np.array(sorted(levels) if levels else [0, 255], dtype=np.float32)


def dither(gray: Image.Image, method: str, levels) -> Image.Image:
    """8-bit gray -> only the panel's tones. Methods: floyd, atkinson, ordered, none."""
    lv = _levels(levels)
    a = np.asarray(gray.convert("L"), dtype=np.float32)
    if method == "none":
        idx = np.abs(a[..., None] - lv[None, None, :]).argmin(axis=2)
        return Image.fromarray(lv[idx].astype(np.uint8))
    if method == "ordered":
        # position between the two surrounding tones, compared with a Bayer threshold
        pos = np.interp(a, lv, np.arange(len(lv)))
        base = np.floor(pos)
        h, w = a.shape
        t = np.tile(_BAYER8, (h // 8 + 1, w // 8 + 1))[:h, :w]
        idx = np.clip(base + ((pos - base) > t), 0, len(lv) - 1).astype(int)
        return Image.fromarray(lv[idx].astype(np.uint8))
    if method == "atkinson":
        return Image.fromarray(_atkinson(a, lv))
    # floyd (default)
    pal = Image.new("P", (1, 1))
    flat = []
    for v in lv.astype(int):
        flat += [int(v)] * 3
    flat += flat[-3:] * (256 - len(lv))
    pal.putpalette(flat)
    return gray.convert("RGB").quantize(palette=pal, dither=Image.Dither.FLOYDSTEINBERG).convert("L")


def _atkinson(a: np.ndarray, lv: np.ndarray) -> np.ndarray:
    """Atkinson error diffusion (spreads 6/8 of the error: brighter, crisper on e-paper)."""
    h, w = a.shape
    buf = np.zeros((h + 2, w + 4), dtype=np.float32)
    buf[:h, 2:w + 2] = a
    out = np.empty((h, w), dtype=np.uint8)
    lvl = lv.tolist()
    for y in range(h):
        row, r1, r2 = buf[y], buf[y + 1], buf[y + 2]
        for x in range(2, w + 2):
            old = row[x]
            new = min(lvl, key=lambda t: abs(t - old))
            out[y, x - 2] = new
            e = (old - new) / 8
            if e:
                row[x + 1] += e
                row[x + 2] += e
                r1[x - 1] += e
                r1[x] += e
                r1[x + 1] += e
                r2[x] += e
    return out


# ---- preparing one item ----------------------------------------------------------------
def prepare(raw: bytes, item: dict, w: int, h: int) -> Image.Image:
    """Crop, rotate, fit, convert to gray and adjust; returns 8-bit gray, not yet dithered."""
    im = ImageOps.exif_transpose(Image.open(io.BytesIO(raw)))
    if im.mode in ("RGBA", "LA", "P"):
        rgba = im.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[-1])
        im = bg
    im = im.convert("RGB")
    crop = item.get("crop")
    if crop and len(crop) == 4:
        l, t, r, b = (max(0.0, min(1.0, float(v))) for v in crop)
        if r - l > 0.02 and b - t > 0.02:
            im = im.crop((round(l * im.width), round(t * im.height), round(r * im.width), round(b * im.height)))
    rot = int(item.get("rotate", 0)) % 360
    if rot:
        im = im.rotate(-rot, expand=True)  # clockwise
    if item.get("fit", "contain") == "cover":
        im = ImageOps.fit(im, (w, h), Image.Resampling.LANCZOS)
    else:
        im.thumbnail((w, h), Image.Resampling.LANCZOS)
        if im.width < w and im.height < h:  # small source: scale up to fit
            s = min(w / im.width, h / im.height)
            im = im.resize((round(im.width * s), round(im.height * s)), Image.Resampling.LANCZOS)
    adj = DEFAULT_ADJUST | (item.get("adjust") or {})
    wr, wg, wb = FILTERS.get(adj.get("filter", "none"), FILTERS["none"])
    g = im.convert("L", (wr, wg, wb, 0))
    if adj.get("autocontrast", True):
        g = ImageOps.autocontrast(g, cutoff=1)
    gamma = float(adj.get("gamma", 1.0))
    if abs(gamma - 1) > 0.01:
        g = g.point([round(255 * ((v / 255) ** gamma)) for v in range(256)])
    g = ImageEnhance.Brightness(g).enhance(float(adj.get("brightness", 1.0)))
    g = ImageEnhance.Contrast(g).enhance(float(adj.get("contrast", 1.0)))
    sharp = float(adj.get("sharpness", 1.0))
    if abs(sharp - 1) > 0.01:
        g = ImageEnhance.Sharpness(g).enhance(sharp)
    return g


_CACHE: OrderedDict[str, Image.Image] = OrderedDict()


def render_item(raw: bytes, meta: dict, item: dict, w: int, h: int, levels, caption: bool = True) -> Image.Image:
    """The artwork as the X4 will show it in a w x h box: picture + museum label.
    Items may override the label: title, artist, date, museum."""
    meta = dict(meta) | {k: item[k] for k in ("title", "artist", "date", "museum") if item.get(k)}
    key = hashlib.sha1(raw[:4096] + str(len(raw)).encode() + json.dumps(
        [item, meta.get("title"), w, h, levels, caption], sort_keys=True, default=str).encode()).hexdigest()
    if key in _CACHE:
        _CACHE.move_to_end(key)
        return _CACHE[key].copy()
    out = _render(raw, meta, item, w, h, levels, caption)
    _CACHE[key] = out
    while len(_CACHE) > 40:
        _CACHE.popitem(last=False)
    return out.copy()


def _render(raw, meta, item, w, h, levels, caption) -> Image.Image:
    mode = item.get("caption", "auto") if caption else "none"
    has_text = any(meta.get(k) for k in ("title", "artist", "museum"))
    if not has_text:
        mode = "none"
    side_w, min_side, below_h, gap = 300, 170, 58, 18
    m = 14  # the label keeps clear of the screen's edges (the picture may touch them)
    fit = item.get("fit", "contain")
    if mode == "auto":
        if fit == "cover":
            mode = "below"
        else:
            # whichever leaves the picture bigger: the label beside it (as narrow as 170 px,
            # so a picture can run from top to bottom) or under it
            probe = prepare(raw, item, w, h)
            ar = probe.width / max(1, probe.height)
            side_w_pic = min(w - gap - m - min_side, h * ar)
            below_h_pic = min(h - below_h, w / ar)
            mode = "side" if side_w_pic * side_w_pic / ar >= below_h_pic * below_h_pic * ar else "below"
    if mode == "side":
        pic = prepare(raw, item, w - gap - m - min_side, h)
    elif mode == "below":
        pic = prepare(raw, item, w, h - below_h)
    else:
        pic = prepare(raw, item, w, h)
    pic = dither(pic, item.get("dither", "floyd"), levels)

    canvas = Image.new("L", (w, h), 255)
    d = ImageDraw.Draw(canvas)
    d.fontmode = "L" if levels else "1"
    if mode == "side":
        cap_w = min(side_w, w - pic.width - gap - m)  # all the room left, up to 300 px
        total = pic.width + gap + cap_w
        x0 = (w - total) // 2
        y0 = (h - pic.height) // 2
        canvas.paste(pic, (x0, y0))
        lab_h = min(pic.height, h - m - y0)  # the last line above the bottom edge
        _label(d, (x0 + pic.width + gap, y0, cap_w, lab_h), meta, align_bottom=True)
    elif mode == "below":
        x0 = (w - pic.width) // 2
        y0 = max(0, (h - below_h - pic.height) // 2)
        canvas.paste(pic, (x0, y0))
        lx = max(x0, m)
        _label(d, (lx, y0 + pic.height + 10, min(max(pic.width, 300), w - lx - m), below_h - 10), meta,
               align_bottom=False, one_line=True)
    else:
        canvas.paste(pic, ((w - pic.width) // 2, (h - pic.height) // 2))
    if levels:
        lut = [min(levels, key=lambda t: abs(t - v)) for v in range(256)]
        canvas = canvas.point(lut)
    return canvas


def _wrap(d, text, f, width, max_lines):
    words, lines, line = str(text).split(), [], ""
    for wd in words:
        trial = f"{line} {wd}".strip()
        if d.textlength(trial, font=f) <= width or not line:
            line = trial
        else:
            lines.append(line)
            line = wd
    if line:
        lines.append(line)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        while lines[-1] and d.textlength(lines[-1] + "…", font=f) > width:
            lines[-1] = lines[-1][:-1]
        lines[-1] = lines[-1].rstrip() + "…"
    return lines


def _label(d, box, meta, align_bottom: bool, one_line: bool = False):
    """Museum-style wall label: title, artist + date, museum."""
    x, y, w, h = box
    tf = get_font(17, "serif", "regular", True)
    af = get_font(14, "sans", "regular")
    mf = get_font(11, "sans", "medium")
    title = (meta.get("title") or "").strip()
    sub = ", ".join(s for s in (meta.get("artist"), meta.get("date")) if s)
    museum = (meta.get("museum") or "").upper()
    if one_line:
        blocks = [(_wrap(d, title, tf, w, 1), tf, 22)]
        line2 = " · ".join(s for s in (sub, meta.get("museum") or "") if s)
        if line2:
            blocks.append((_wrap(d, line2, af, w, 1), af, 19))
    else:
        # use as many title lines as the space allows before shortening it
        for title_lines in range(10, 0, -1):
            blocks = [(_wrap(d, title, tf, w, title_lines), tf, 22)]
            if sub:
                blocks.append((_wrap(d, sub, af, w, 3), af, 19))
            if museum:
                blocks.append((_wrap(d, museum, mf, w, 2), mf, 15))
            if sum(len(ls) * lh for ls, _, lh in blocks) + 6 * (len(blocks) - 1) <= h:
                break
    total = sum(len(ls) * lh for ls, _, lh in blocks) + 6 * (len(blocks) - 1)
    ty = y + (h - total if align_bottom else 0)
    for i, (ls, f, lh) in enumerate(blocks):
        for ln in ls:
            d.text((x, ty + lh * 0.8), ln, font=f, anchor="ls", fill=0)
            ty += lh
        ty += 6


# ---- importing a list of artworks (a CSV, e.g. exported from Obsidian or a spreadsheet) ----
CSV_FIELDS = {"title": ("title", "name", "file name", "filename", "painting", "artwork"),
              "artist": ("artist", "painter", "author", "creator"),
              "year": ("year", "date"),
              "place": ("location", "place", "museum", "where", "collection"),
              "image": ("image", "url", "link", "picture", "img")}


def _plain(v: str) -> str:
    """[[Wiki links]] and markdown images reduced to their text or address."""
    v = str(v or "").strip()
    m = re.search(r"!\[[^\]]*\]\(([^)\s]+)\)", v)
    if m:
        return m.group(1)
    return re.sub(r"\[\[([^\]|]+)(?:\|([^\]]+))?\]\]", lambda m: m.group(2) or m.group(1), v).strip()


def csv_text(data: bytes) -> str:
    """UTF-8, or the Windows encoding that Excel saves a plain CSV in."""
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", "replace")


def parse_csv(text: str) -> list[dict]:
    """Rows of {title, artist, year, place, image} from a CSV with a header row, separated by
    commas, semicolons or tabs; other columns and empty rows are ignored."""
    import csv
    import io

    text = text.lstrip("\ufeff\r\n ")
    first = text.split("\n", 1)[0]
    rows = list(csv.reader(io.StringIO(text), delimiter=max(",;\t", key=first.count)))
    if not rows:
        raise ValueError("that CSV is empty")
    head = [h.strip().lower() for h in rows[0]]
    col = {k: next((head.index(n) for n in names if n in head), None) for k, names in CSV_FIELDS.items()}
    if col["image"] is None:
        raise ValueError("the first row must name the columns, one of them `image` with each picture's link; found: "
                         + (", ".join(h for h in head if h)[:200] or "nothing"))
    out = []
    for r in rows[1:]:
        get = lambda k: _plain(r[col[k]]) if col[k] is not None and col[k] < len(r) else ""
        row = {k: get(k) for k in CSV_FIELDS}
        if any(row.values()):
            out.append(row)
    return out


def fix_link(url: str) -> str:
    """thumb.wikimedia.org is not a real host: Wikimedia's thumbnails live on upload.wikimedia.org."""
    return re.sub(r"^https?://thumb\.wikimedia\.org/", "https://upload.wikimedia.org/", url.strip())
