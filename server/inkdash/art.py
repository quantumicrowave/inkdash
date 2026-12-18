"""Artwork sources, image preparation and dithering for the e-paper panel.

An artwork is referenced as:
  aic:<id>   Art Institute of Chicago          (public domain works)
  met:<id>   The Metropolitan Museum of Art    (Open Access)
  cma:<id>   Cleveland Museum of Art           (Open Access, CC0)
  wmc:<file name>  Wikimedia Commons             (free licences; the label shows which)
  file:<path relative to /config/art>          your own images
  https://…                                    any image URL

A collection item adds how to show it:
  crop: [left, top, right, bottom]   fractions of the picture (0..1)
  rotate: 0 | 90 | 180 | 270
  fit: contain | cover
  dither: floyd | atkinson | ordered | none
  adjust: {brightness, contrast, gamma, sharpness, filter, autocontrast}
  caption: auto | side | below | none
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
from collections import OrderedDict
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps

from .canvas import font as get_font
from .config import ART_DIR, DATA_DIR

AIC_API = "https://api.artic.edu/api/v1"
MET_API = "https://collectionapi.metmuseum.org/public/collection/v1"
MET_SEARCH = "https://collectionapi.metmuseum.org/public/collection/v1.1/search"
CMA_API = "https://openaccess-api.clevelandart.org/api/artworks"
WMC_API = "https://commons.wikimedia.org/w/api.php"
IMAGE_HOSTS = {"www.artic.edu", "images.metmuseum.org", "openaccess-cdn.clevelandart.org", "upload.wikimedia.org"}
# where the pieces are: each museum's API has only its own collection
MUSEUMS = {"aic": "Art Institute of Chicago", "met": "The Metropolitan Museum of Art, New York",
           "cma": "Cleveland Museum of Art", "wmc": "Wikimedia Commons"}
WIKIDATA_API = "https://www.wikidata.org/w/api.php"
IMG_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff"}

# Every request identifies itself honestly as inkdash; AIC and Wikimedia ask for that.
UA = "inkdash/1.5 (https://github.com/quantumicrowave/inkdash; self-hosted e-paper dashboard)"
AIC_HEADERS = {"AIC-User-Agent": UA}
IMAGE_HEADERS = {"User-Agent": UA}
WMC_HEADERS = {"User-Agent": UA}

FILTERS = {  # red, green, blue weights for color -> gray, like B&W photography filters
    "none": (0.299, 0.587, 0.114), "red": (0.70, 0.25, 0.05), "orange": (0.55, 0.38, 0.07),
    "yellow": (0.45, 0.47, 0.08), "green": (0.25, 0.65, 0.10), "blue": (0.15, 0.25, 0.60),
}
DEFAULT_ADJUST = {"brightness": 1.05, "contrast": 1.1, "gamma": 1.0, "sharpness": 1.2, "filter": "none",
                  "autocontrast": True}


# ---- sources -----------------------------------------------------------------------
# ---- polite fetching -----------------------------------------------------------------
# Museums allow a modest rate (the Art Institute: about 60 requests a minute per address)
# and block addresses that go over it. So every image is fetched once and kept on disk,
# requests to one host go one or two at a time with a gap, and after a refusal (403/429)
# inkdash leaves that host alone for a while instead of asking again.
IMAGE_CACHE = DATA_DIR / "art-cache"
HOST_GAP = {"www.artic.edu": 1.1, "api.artic.edu": 1.1}  # seconds between requests
HOST_PAUSE = 20 * 60  # after a refusal
_host_locks: dict[str, asyncio.Semaphore] = {}
_host_last: dict[str, float] = {}
BLOCKED: dict[str, float] = {}  # host -> time it may be asked again


class HostPaused(Exception):
    pass


def _host(url: str) -> str:
    from urllib.parse import urlparse

    return urlparse(url).hostname or ""


async def polite(url: str, call):
    """Run call() for a request to url's host, paced and paused as above."""
    import time

    host = _host(url)
    until = BLOCKED.get(host, 0)
    if until > time.time():
        mins = max(1, round((until - time.time()) / 60))
        raise HostPaused(f"{host} refused recent requests; inkdash waits {mins} more min before asking again")
    sem = _host_locks.setdefault(host, asyncio.Semaphore(1 if host in HOST_GAP else 3))
    async with sem:
        gap = HOST_GAP.get(host, 0.2)
        wait = _host_last.get(host, 0) + gap - time.time()
        if wait > 0:
            await asyncio.sleep(wait)
        try:
            return await call()
        except Exception as e:
            code = getattr(getattr(e, "response", None), "status_code", None)
            if code in (403, 429):
                BLOCKED[host] = time.time() + HOST_PAUSE
            raise
        finally:
            _host_last[host] = time.time()


async def fetch_image(http, url: str) -> bytes:
    key = IMAGE_CACHE / (hashlib.sha1(url.encode()).hexdigest() + ".img")
    if key.exists():
        return key.read_bytes()
    data = await polite(url, lambda: http.bytes(url, headers=IMAGE_HEADERS, ttl=3600))
    IMAGE_CACHE.mkdir(parents=True, exist_ok=True)
    key.write_bytes(data)
    _trim_cache()
    return data


async def _json(http, url: str, **kw):
    return await polite(url, lambda: http.json(url, **kw))


def _trim_cache(limit: int = 400 * 1024 * 1024) -> None:
    files = sorted(IMAGE_CACHE.glob("*.img"), key=lambda p: p.stat().st_mtime)
    total = sum(p.stat().st_size for p in files)
    while files and total > limit:
        p = files.pop(0)
        total -= p.stat().st_size
        p.unlink(missing_ok=True)


def _strip_html(s: str) -> str:
    import html
    import re
    return html.unescape(re.sub(r"<[^>]+>", "", s or "")).strip()


def _wmc_meta(page: dict) -> dict | None:
    ii = (page.get("imageinfo") or [{}])[0]
    url = ii.get("thumburl") or ii.get("url")
    if not url:
        return None
    m = ii.get("extmetadata") or {}

    def val(k):
        return _strip_html((m.get(k) or {}).get("value", ""))

    title = val("ObjectName") or page.get("title", "").removeprefix("File:").rsplit(".", 1)[0].replace("_", " ")
    lic = val("LicenseShortName")
    return {"title": title, "artist": val("Artist")[:80], "date": val("DateTimeOriginal")[:40],
            "museum": "Wikimedia Commons" + (f" · {lic}" if lic else ""), "image": url, "licence": lic}


def _claim_id(claims: dict, prop: str) -> str | None:
    """The current value (an item id) of a Wikidata/Commons statement: preferred rank
    first, and not one that has ended (a work that moved to another collection)."""
    vals = [c for c in claims.get(prop) or [] if c.get("rank") != "deprecated"
            and not (c.get("qualifiers") or {}).get("P582")]
    vals.sort(key=lambda c: c.get("rank") != "preferred")
    for c in vals:
        v = ((c.get("mainsnak") or {}).get("datavalue") or {}).get("value")
        if isinstance(v, dict) and v.get("id"):
            return v["id"]
    return None


async def _wmc_where(http, pageid) -> str:
    """The collection a Commons picture's artwork is in, from its structured data: the file's
    "digital representation of" (P6243) artwork on Wikidata, and that artwork's collection
    (P195, else its location, P276). "" when Commons or Wikidata doesn't say."""
    if not pageid:
        return ""
    try:
        mid = f"M{pageid}"
        r = await _json(http, WMC_API, params={"action": "wbgetentities", "ids": mid, "format": "json"},
                        headers=WMC_HEADERS, ttl=30 * 86400)
        ent = (r.get("entities") or {}).get(mid) or {}
        st = ent.get("statements") or {}
        if not isinstance(st, dict):  # an empty list when the file has none
            return ""
        place = _claim_id(st, "P195")
        if not place and (art := _claim_id(st, "P6243")):
            r = await _json(http, WIKIDATA_API, params={"action": "wbgetentities", "ids": art, "props": "claims",
                                                        "format": "json"}, headers=WMC_HEADERS, ttl=30 * 86400)
            claims = ((r.get("entities") or {}).get(art) or {}).get("claims") or {}
            place = _claim_id(claims, "P195") or _claim_id(claims, "P276")
        if not place:
            return ""
        r = await _json(http, WIKIDATA_API, params={"action": "wbgetentities", "ids": place, "props": "labels",
                                                    "languages": "en", "languagefallback": 1, "format": "json"},
                        headers=WMC_HEADERS, ttl=30 * 86400)
        labels = ((r.get("entities") or {}).get(place) or {}).get("labels") or {}
        return (labels.get("en") or next(iter(labels.values()), {})).get("value", "")
    except Exception:
        return ""


# Wikimedia only serves thumbnails at its standard widths (others get 400/429 since 2026):
# 1280 for the X4, 500 for search results.
WMC_PROPS = {"prop": "imageinfo", "iiprop": "url|size|extmetadata", "iiurlwidth": 1280, "format": "json",
             "iiextmetadatafilter": "ObjectName|Artist|DateTimeOriginal|LicenseShortName"}


async def resolve(http, ref: str) -> dict:
    """Metadata incl. an image URL or local file for a reference."""
    kind, _, key = ref.partition(":")
    if kind == "aic":
        r = await _json(http, f"{AIC_API}/artworks/{key}", params={
            "fields": "id,title,artist_title,artist_display,date_display,image_id"}, headers=AIC_HEADERS,
            ttl=30 * 86400)
        d = r["data"]
        if not d.get("image_id"):
            raise ValueError(f"AIC {key} has no image")
        return {"title": d.get("title"), "date": d.get("date_display"), "museum": MUSEUMS["aic"],
                "artist": d.get("artist_title") or (d.get("artist_display") or "").split("\n")[0],
                "image": f"https://www.artic.edu/iiif/2/{d['image_id']}/full/843,/0/default.jpg"}
    if kind == "met":
        d = await _json(http, f"{MET_API}/objects/{key}", ttl=30 * 86400)
        img = d.get("primaryImage") or d.get("primaryImageSmall")
        if not img:
            raise ValueError(f"Met {key} has no public image")
        return {"title": d.get("title"), "artist": d.get("artistDisplayName"), "date": d.get("objectDate"),
                "museum": MUSEUMS["met"], "image": d.get("primaryImageSmall") or img}
    if kind == "cma":
        d = (await _json(http, f"{CMA_API}/{key}", ttl=30 * 86400))["data"]
        img = ((d.get("images") or {}).get("web") or {}).get("url")
        if not img:
            raise ValueError(f"Cleveland {key} has no open-access image")
        creators = d.get("creators") or []
        artist = (creators[0].get("description") or "").split(" (")[0] if creators else ""
        return {"title": d.get("title"), "artist": artist, "date": d.get("creation_date"),
                "museum": MUSEUMS["cma"], "image": img}
    if kind == "wmc":
        r = await _json(http, WMC_API, params={"action": "query", "titles": f"File:{key}"} | WMC_PROPS,
                            headers=WMC_HEADERS, ttl=30 * 86400)
        page = next(iter((r.get("query") or {}).get("pages", {}).values()), {})
        meta = _wmc_meta(page)
        if not meta:
            raise ValueError(f"Wikimedia Commons has no image called {key}")
        where = await _wmc_where(http, page.get("pageid"))
        if where:  # where the piece is, as the museums' own labels say; the licence only if it isn't free
            lic = meta.get("licence", "")
            free = not lic or lic.lower().startswith(("public domain", "pd", "cc0"))
            meta["museum"] = where + ("" if free else f" · {lic}")
        return meta
    if kind == "file":
        p = (ART_DIR / key).resolve()
        if ART_DIR.resolve() not in p.parents or not p.exists():
            raise ValueError(f"no such file in /config/art: {key}")
        meta = {"title": p.stem.replace("_", " ").replace("-", " "), "artist": "", "date": "", "museum": ""}
        side = p.with_suffix(".txt")
        if side.exists():  # optional sidecar: title / artist / date / museum, one per line
            lines = [x.strip() for x in side.read_text(encoding="utf-8").splitlines()] + [""] * 4
            meta = {"title": lines[0] or meta["title"], "artist": lines[1], "date": lines[2], "museum": lines[3]}
        return meta | {"file": str(p)}
    if ref.startswith("http"):
        return {"title": "", "artist": "", "date": "", "museum": "", "image": ref}
    raise ValueError(f"unknown artwork reference: {ref}")


# Every artwork that has been shown or previewed is kept for good in /config/art/saved
# (picture + label), so a collection works from disk: no museum is asked again, after a
# restart or an update, unless the artwork leaves every collection (then it's deleted).
SAVED_DIR = ART_DIR / "saved"
SAVED_V = 2  # 2: labels say where the piece is (Wikimedia: from Wikidata); older ones are asked again once


def _saved_paths(ref: str) -> tuple[Path, Path]:
    name = hashlib.sha1(ref.encode()).hexdigest()[:20]
    return SAVED_DIR / f"{name}.img", SAVED_DIR / f"{name}.json"


async def resolve_image(http, ref: str) -> tuple[dict, bytes]:
    if not ref.startswith("file:"):
        img_p, meta_p = _saved_paths(ref)
        if img_p.exists() and meta_p.exists():
            try:
                meta = json.loads(meta_p.read_text(encoding="utf-8"))
            except Exception:
                meta = None
            if meta is not None:
                if meta.get("v") != SAVED_V:
                    try:
                        meta = await resolve(http, ref) | {"v": SAVED_V}
                        meta_p.write_text(json.dumps(meta), encoding="utf-8")
                    except Exception:
                        pass  # keep the old label
                return meta, img_p.read_bytes()
    meta = await resolve(http, ref)
    raw = Path(meta["file"]).read_bytes() if "file" in meta else await fetch_image(http, meta["image"])
    check_image(raw)
    if not ref.startswith("file:"):
        SAVED_DIR.mkdir(parents=True, exist_ok=True)
        img_p.write_bytes(raw)
        meta_p.write_text(json.dumps(meta | {"v": SAVED_V}), encoding="utf-8")
    return meta, raw


def prune_saved(collections: dict) -> int:
    """Drop saved artworks that are in no collection any more."""
    keep = {_saved_paths(it.get("ref", ""))[0].stem for c in (collections or {}).values()
            for it in c.get("items") or []}
    n = 0
    for p in SAVED_DIR.glob("*.img") if SAVED_DIR.exists() else []:
        if p.stem not in keep:
            p.unlink(missing_ok=True)
            p.with_suffix(".json").unlink(missing_ok=True)
            n += 1
    return n


def check_image(raw: bytes) -> None:
    try:
        Image.open(io.BytesIO(raw)).verify()
    except Exception:
        raise ValueError("not a readable image")


async def search(http, source: str, q: str) -> list[dict]:
    out = []
    if source == "aic":
        r = await _json(http, f"{AIC_API}/artworks/search", params={
            "q": q, "query[term][is_public_domain]": "true", "limit": 40,
            "fields": "id,title,artist_title,date_display,image_id"}, headers=AIC_HEADERS, ttl=3600)
        for d in r.get("data", []):
            if d.get("image_id"):
                out.append({"ref": f"aic:{d['id']}", "title": d.get("title"), "artist": d.get("artist_title"),
                            "date": d.get("date_display"), "museum": MUSEUMS["aic"],
                            "thumb": f"https://www.artic.edu/iiif/2/{d['image_id']}/full/200,/0/default.jpg"})
    elif source == "met":
        try:
            r = await _json(http, MET_SEARCH, params={"q": q, "hasImages": "true", "limit": 40}, ttl=3600)
        except Exception as e:
            if "403" in str(e):
                raise ValueError("the Met's API refused requests from this server (403). Its bot protection blocks "
                                 "some addresses; Cleveland, Chicago and Wikimedia Commons cover most of the same "
                                 "artists.")
            raise

        async def one(i):
            try:
                d = await _json(http, f"{MET_API}/objects/{i}", ttl=86400)
                if d.get("isPublicDomain") and d.get("primaryImageSmall"):
                    return {"ref": f"met:{i}", "title": d.get("title"), "artist": d.get("artistDisplayName"),
                            "date": d.get("objectDate"), "museum": MUSEUMS["met"], "thumb": d["primaryImageSmall"]}
            except Exception:
                return None

        out = [x for x in await asyncio.gather(*[one(i) for i in (r.get("objectIDs") or [])[:30]]) if x]
    elif source == "cma":
        r = await _json(http, CMA_API + "/", params={"q": q, "has_image": 1, "cc0": 1, "limit": 40,
                                                   "fields": "id,title,creators,creation_date,images"}, ttl=3600)
        for d in r.get("data", []):
            web = ((d.get("images") or {}).get("web") or {}).get("url")
            if web:
                creators = d.get("creators") or []
                out.append({"ref": f"cma:{d['id']}", "title": d.get("title"), "date": d.get("creation_date"),
                            "artist": (creators[0].get("description") or "").split(" (")[0] if creators else "",
                            "museum": MUSEUMS["cma"], "thumb": web})
    elif source == "wmc":
        r = await _json(http, WMC_API, params={"action": "query", "generator": "search", "gsrnamespace": 6,
                                             "gsrsearch": f"{q} filetype:bitmap", "gsrlimit": 40}
                                     | WMC_PROPS | {"iiurlwidth": 500},
                            headers=WMC_HEADERS, ttl=3600)
        pages = sorted((r.get("query") or {}).get("pages", {}).values(), key=lambda p: p.get("index", 0))
        for p in pages:
            meta = _wmc_meta(p)
            if meta:
                out.append({"ref": "wmc:" + p["title"].removeprefix("File:"), "title": meta["title"],
                            "artist": meta["artist"], "date": meta["date"], "museum": meta["museum"],
                            "thumb": meta["image"]})
    else:
        raise ValueError("source must be met, cma, aic or wmc")
    return out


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
