"""Artworks: your own pictures, prepared and dithered for the e-paper panel.

Every artwork is a picture file in /config/art, referenced as `file:<path>`: one you
uploaded, one the server downloaded from a link you gave it (both in uploads/), or one of
the public-domain examples inkdash ships with (examples/). Its label (title, artist, date,
where it is) comes from the collection item, else from a sidecar `<name>.txt` next to the
picture (four lines: title, artist, date, where it is).

A collection item adds how to show it:
  crop: [left, top, right, bottom]   fractions of the picture (0..1)
  rotate: 0 | 90 | 180 | 270
  fit: contain | cover
  dither: floyd | atkinson | ordered | none
  adjust: {brightness, contrast, gamma, sharpness, filter, autocontrast}
  caption: auto | side | below | none
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import shutil
from collections import OrderedDict
from pathlib import Path
from urllib.parse import unquote, urlparse

import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageOps

from .canvas import font as get_font
from .config import ART_DIR

IMG_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff"}
UPLOADS = ART_DIR / "uploads"
EXAMPLES_SRC = Path(__file__).parent / "example" / "art"  # shipped with inkdash
EXAMPLES = ART_DIR / "examples"
MAX_DOWNLOAD = 40 * 1024 * 1024
UA = "inkdash (https://github.com/quantumicrowave/inkdash; self-hosted e-paper dashboard)"

FILTERS = {  # red, green, blue weights for color -> gray, like B&W photography filters
    "none": (0.299, 0.587, 0.114), "red": (0.70, 0.25, 0.05), "orange": (0.55, 0.38, 0.07),
    "yellow": (0.45, 0.47, 0.08), "green": (0.25, 0.65, 0.10), "blue": (0.15, 0.25, 0.60),
}
DEFAULT_ADJUST = {"brightness": 1.05, "contrast": 1.1, "gamma": 1.0, "sharpness": 1.2, "filter": "none",
                  "autocontrast": True}


def install_examples() -> None:
    """Puts the bundled public-domain works in /config/art/examples (missing ones only)."""
    EXAMPLES.mkdir(parents=True, exist_ok=True)
    for p in EXAMPLES_SRC.glob("*"):
        if p.suffix.lower() in IMG_EXT | {".txt"} and not (EXAMPLES / p.name).exists():
            shutil.copy(p, EXAMPLES / p.name)


def example_collection() -> dict:
    return {"name": "Public domain classics",
            "items": [{"ref": f"file:examples/{p.name}"} for p in sorted(EXAMPLES_SRC.glob("*.jpg"))]}


def resolve(ref: str) -> dict:
    """The label from the sidecar (if any) and the picture's path, for `file:` references."""
    kind, _, key = ref.partition(":")
    if kind != "file":
        raise ValueError(f"not a picture in /config/art: {ref} (pictures come from uploads or links now)")
    p = (ART_DIR / key).resolve()
    if ART_DIR.resolve() not in p.parents or not p.exists():
        raise ValueError(f"no such picture in /config/art: {key}")
    meta = {"title": p.stem.replace("_", " ").replace("-", " ").capitalize(), "artist": "", "date": "", "museum": ""}
    side = p.with_suffix(".txt")
    if side.exists():
        lines = [x.strip() for x in side.read_text(encoding="utf-8").splitlines()] + [""] * 4
        meta = {"title": lines[0] or meta["title"], "artist": lines[1], "date": lines[2], "museum": lines[3]}
    return meta | {"file": str(p)}


async def resolve_image(http, ref: str) -> tuple[dict, bytes]:
    meta = resolve(ref)
    raw = Path(meta["file"]).read_bytes()
    check_image(raw)
    return meta, raw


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
    """A picture from your computer: kept in /config/art/uploads. Returns its reference."""
    check_image(data)
    p = _free_name(name)
    p.write_bytes(data)
    return f"file:uploads/{p.name}"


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


def prune_uploads(collections: dict) -> int:
    """Uploaded or downloaded pictures that no collection uses any more are deleted."""
    used = {it.get("ref", "") for c in (collections or {}).values() for it in c.get("items") or []}
    n = 0
    for p in UPLOADS.glob("*") if UPLOADS.exists() else []:
        if p.suffix.lower() in IMG_EXT and f"file:uploads/{p.name}" not in used:
            p.unlink(missing_ok=True)
            p.with_suffix(".txt").unlink(missing_ok=True)
            n += 1
    return n


def folder_files() -> list[str]:
    return sorted(str(p.relative_to(ART_DIR)) for p in ART_DIR.rglob("*") if p.suffix.lower() in IMG_EXT)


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
    side_w, below_h, gap = 230, 58, 18
    fit = item.get("fit", "contain")
    if mode == "auto":
        if fit == "cover":
            mode = "below"
        else:
            probe = prepare(raw, item, w, h)
            mode = "side" if w - probe.width >= side_w * 0.8 + gap else "below"
    if mode == "side":
        pic = prepare(raw, item, w - side_w - gap, h)
    elif mode == "below":
        pic = prepare(raw, item, w, h - below_h)
    else:
        pic = prepare(raw, item, w, h)
    pic = dither(pic, item.get("dither", "floyd"), levels)

    canvas = Image.new("L", (w, h), 255)
    d = ImageDraw.Draw(canvas)
    d.fontmode = "L" if levels else "1"
    if mode == "side":
        cap_w = min(side_w, w - pic.width - gap)
        total = pic.width + gap + cap_w
        x0 = (w - total) // 2
        y0 = (h - pic.height) // 2
        canvas.paste(pic, (x0, y0))
        _label(d, (x0 + pic.width + gap, y0, cap_w, pic.height), meta, align_bottom=True)
    elif mode == "below":
        x0 = (w - pic.width) // 2
        y0 = max(0, (h - below_h - pic.height) // 2)
        canvas.paste(pic, (x0, y0))
        _label(d, (x0, y0 + pic.height + 10, max(pic.width, 300), below_h - 10), meta, align_bottom=False,
               one_line=True)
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
