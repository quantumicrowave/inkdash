"""Renders every example dashboard with canned API responses (no network).

    INKDASH_CONFIG=/tmp/inkdash-test python tests/render_samples.py out_dir
"""
import asyncio
import math
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("INKDASH_CONFIG", "/tmp/inkdash-test")

from PIL import Image, ImageDraw  # noqa: E402

from inkdash import plugins, render  # noqa: E402
from inkdash.config import Config  # noqa: E402
from inkdash.store import Http, State  # noqa: E402

NOW = datetime.now().replace(minute=0, second=0, microsecond=0)


def meteo():
    times = [NOW.replace(hour=0) + timedelta(hours=i) for i in range(72)]
    temp = [9 + 7 * math.sin((t.hour - 9) / 24 * 2 * math.pi) for t in times]
    prob = [0 if t.hour < 13 else 70 if t.hour < 18 else 20 for t in times]
    code = [2 if p < 30 else 61 for p in prob]
    return {
        "current": {"time": NOW.isoformat(timespec="minutes"), "temperature_2m": 11.4, "apparent_temperature": 9.8,
                    "relative_humidity_2m": 71, "weather_code": 2, "wind_speed_10m": 12, "is_day": 1},
        "hourly": {"time": [t.isoformat(timespec="minutes") for t in times], "temperature_2m": temp,
                   "apparent_temperature": [v - 2 for v in temp], "precipitation_probability": prob,
                   "precipitation": [0.6 if p > 50 else 0 for p in prob], "weather_code": code,
                   "wind_speed_10m": [14] * 72, "uv_index": [2] * 72,
                   "is_day": [1 if 8 <= t.hour < 18 else 0 for t in times]},
        "daily": {"time": [(NOW + timedelta(days=i)).date().isoformat() for i in range(3)],
                  "weather_code": [61, 3, 71], "temperature_2m_max": [16.2, 14, 9], "temperature_2m_min": [5.1, 4, -1],
                  "precipitation_probability_max": [70, 20, 60], "precipitation_sum": [3.1, 0, 2],
                  "sunrise": ["2026-12-17T08:31"] * 3, "sunset": ["2026-12-17T17:52"] * 3, "uv_index_max": [2, 2, 1],
                  "wind_speed_10m_max": [20, 15, 10]},
    }


EXPORT = {"count": 2, "nextPageCursor": None, "results": [
    {"user_book_id": 1, "title": "The Overstory", "author": "Richard Powers", "category": "books",
     "cover_image_url": "cover://1", "highlights": [
        {"id": 11, "text": "The best time to plant a tree was twenty years ago. The second-best time is now.",
         "is_favorite": True, "highlighted_at": (NOW - timedelta(days=1)).isoformat() + "Z", "tags": []},
        {"id": 13, "text": "If you think you are seeing a tree, you are not yet seeing the forest.",
         "is_favorite": False, "highlighted_at": (NOW + timedelta(minutes=10)).isoformat() + "Z", "tags": []},
        {"id": 12, "text": "What you make from a tree should be at least as miraculous as what you cut down.",
         "note": "Use this in the talk.", "is_favorite": True,
         "highlighted_at": (NOW - timedelta(days=2)).isoformat() + "Z", "tags": []}]},
    {"user_book_id": 2, "title": "Four Thousand Weeks", "author": "Oliver Burkeman", "category": "books",
     "highlights": [{"id": 21 + i, "text": f"Highlight number {i} about time and finitude.",
                     "highlighted_at": (NOW - timedelta(days=i * 2)).isoformat() + "Z", "tags": []}
                    for i in range(30)]},
    {"user_book_id": 3, "title": "Middlemarch", "author": "George Eliot", "category": "books",
     "highlights": [{"id": 90, "text": "What do we live for, if it is not to make life less difficult to each other?",
                     "highlighted_at": (NOW - timedelta(days=3)).isoformat() + "Z", "tags": []}]},
    # what the quality filter leaves out: an image, a link, a stray word, a duplicate
    {"user_book_id": 4, "title": "Some article", "author": "Someone", "category": "articles",
     "highlights": [{"id": 95 + i, "text": t, "highlighted_at": NOW.isoformat() + "Z", "tags": []}
                    for i, t in enumerate(["![](https://readwise-assets.example/img.png)",
                                           "https://example.com/a-link", "Yes.",
                                           "The best time to plant a tree was **twenty** years ago. "
                                           "The second-best time is now."])]},
]}

READER = {"results": [{"id": "a", "title": "The Left Hand of Darkness", "author": "Ursula K. Le Guin",
                       "category": "epub", "summary": "An envoy from a galactic union visits the ice planet Gethen, "
                       "whose people have no fixed sex, and must learn to trust a disgraced politician on a long "
                       "journey across the glacier.",
                       "reading_progress": 0.62, "word_count": 96000, "image_url": "cover://2",
                       "last_opened_at": (NOW - timedelta(hours=20)).isoformat() + "Z",
                       "updated_at": (NOW - timedelta(hours=20)).isoformat() + "Z"}], "nextPageCursor": None}


def fake_art():
    import io
    im = Image.new("RGB", (900, 720))
    d = ImageDraw.Draw(im)
    for y in range(720):
        d.line((0, y, 900, y), fill=(40 + y // 6, 90 + y // 8, 160 - y // 8))
    for i in range(14):
        d.ellipse((60 + i * 55, 120 + (i % 4) * 90, 160 + i * 55, 520 + (i % 3) * 40), fill=(20 + i * 8, 70, 30))
    d.ellipse((620, 60, 760, 200), fill=(250, 230, 120))
    b = io.BytesIO()
    im.save(b, "JPEG")
    return b.getvalue()


def fake_cover(seed):
    im = Image.new("RGB", (300, 450), (180, 120, 90) if seed == 1 else (60, 90, 140))
    d = ImageDraw.Draw(im)
    for i in range(0, 450, 30):
        d.ellipse((150 - i // 2, 225 - i // 3, 150 + i // 2, 225 + i // 3), outline=(250, 230, 200), width=3)
    import io
    b = io.BytesIO()
    im.save(b, "JPEG")
    return b.getvalue()


BOOK = {"id": 7, "title": "Middlemarch", "author": "George Eliot", "status": "currently_reading", "progress": 0.447,
        "product": {"word_count": 316059, "page_count": 880, "cover_thumbnail_url": "cover://1",
                    "summary": "A novel of provincial life in an English Midlands town, following the idealistic "
                               "Dorothea Brooke and the ambitious young doctor Tertius Lydgate as marriage, money "
                               "and reform test their hopes."}}


def books_api(url, params):
    if url.endswith("/books"):
        return {"results": [BOOK], "next": None}
    if url.endswith("/sessions"):
        out, pct = [], 0.0
        for i in range(150, -1, -1):
            if i % 7 in (3,):
                continue
            d = (NOW - timedelta(days=i))
            if i == 0:
                d = NOW
            step = 0.002 + 0.006 * abs(math.sin(i))
            out.append({"id": 1000 + i, "book_id": 7, "format": "ebook", "local_date": d.date().isoformat(),
                        "started_at": d.isoformat() + "Z", "ended_at": (d + timedelta(minutes=40)).isoformat() + "Z",
                        "percent_at_start": pct, "percent_at_end": pct + step, "total_time_seconds": 2400,
                        "total_xp": 9000})
            pct += step
        return {"results": out, "next": None}
    if "sessions-by-day" in url:
        frm = datetime.fromisoformat(params["from"]).date()
        to = datetime.fromisoformat(params["to"]).date()
        res, d = [], frm
        while d <= to:
            i = (NOW.date() - d).days
            on = i <= 150 and i % 7 != 3
            res.append({"date": d.isoformat(), "session_count": int(on), "total_time_seconds": 2400 * on,
                        "total_xp": 9000 * on, "book_ids": [7] if on else []})
            d += timedelta(days=1)
        return {"results": res}
    if "stats/summary" in url:
        return {"period": "year", "year": NOW.year, "books_finished": 17, "target_books_read": 24}
    raise AssertionError(url)


async def fake_json(self, url, params=None, headers=None, ttl=0, method="GET", body=None):
    if "/books/api/v1" in url:
        return books_api(url, params or {})
    if "collectionapi.metmuseum.org" in url and "/objects/" in url:
        return {"title": "Cypresses", "artistDisplayName": "Vincent van Gogh", "objectDate": "1889",
                "primaryImage": "art://1", "primaryImageSmall": "art://1", "isPublicDomain": True}
    if "immich:2283/api/search/metadata" in url:  # Immich 3: an album's photos come from the search
        return {"assets": {"nextPage": None, "items": [
            {"id": f"00000000-0000-0000-0000-00000000000{i}", "type": "IMAGE",
             "exifInfo": {"city": "Lisbon", "country": "Portugal", "dateTimeOriginal": f"2024-05-0{i + 1}T10:00:00Z"}}
            for i in range(3)] if body.get("albumIds") == ["album-1"] else
            [{"id": f"00000000-0000-0000-0000-0000000{body['takenAfter'][8:10]}0aa", "type": "IMAGE",
              "exifInfo": {"city": "Porto", "country": "Portugal", "dateTimeOriginal": body["takenAfter"][:10] + "T12:00:00Z"}}]
            if body.get("takenAfter", "").startswith("2019-") else []}}
    if "immich:2283/api/server/ping" in url:
        return {"res": "pong"}
    if url.endswith("immich:2283/api/albums"):
        return [{"id": "album-1", "albumName": "Lisbon", "assetCount": 3}]
    if "air-quality-api.open-meteo" in url:
        hours = 24
        return {"current": {"european_aqi": 34, "pm2_5": 9.4, "pm10": 17.2, "ozone": 61},
                "hourly": {"grass_pollen": [0.2 * i for i in range(hours)], "olive_pollen": [0] * hours,
                           "birch_pollen": [0.1] * hours, "alder_pollen": [60] * hours,
                           "mugwort_pollen": [None] * hours, "ragweed_pollen": [0] * hours}}
    if "open-meteo" in url:
        return meteo()
    if "/v2/review/" in url:
        return {"highlights": [{"id": 501, "text": "We are the cosmos made conscious and life is the means by which "
                                        "the universe understands itself.", "title": "Cosmos", "author": "Carl Sagan"},
                               {"id": 502, "text": "Short one.", "title": "Book", "author": "Someone"}]}
    if "/v2/export/" in url:
        return EXPORT
    if "/v3/list/" in url:
        return READER
    return await ORIG_JSON(self, url, params=params, headers=headers, ttl=ttl, method=method, body=body)


async def fake_bytes(self, url, headers=None, ttl=86400):
    if url.startswith("cover://"):
        return fake_cover(int(url[-1]))
    if "immich:2283" in url:
        return fake_art()
    if url.startswith("art://"):
        return fake_art()
    return await ORIG_BYTES(self, url, headers=headers, ttl=ttl)


ORIG_JSON, ORIG_BYTES = Http.json, Http.bytes
Http.json, Http.bytes = fake_json, fake_bytes


async def main(out: Path):
    from inkdash.config import TEMPLATE_DIR

    out.mkdir(parents=True, exist_ok=True)
    cfg = Config()
    cfg.secrets |= {"readwise_token": "x", "immich_url": "http://immich:2283", "immich_key": "k"}
    cfg.photo_lists = {"on-this-day": {"source": "on-this-day"}, "lisbon": {"name": "Lisbon", "albums": ["album-1"], "order": "oldest"}}
    http, state = Http(), State()
    plugins.load_builtins()
    from inkdash.sources import resolve_dashboard

    cases = [(p.stem, p.stem, {"list": "lisbon"} if p.stem == "immich" else None)
             for p in sorted(TEMPLATE_DIR.glob("*.yaml"))]
    for name, tid, variables in cases:
        dash = resolve_dashboard({"template": tid, "variables": variables}, cfg.settings)
        dash.setdefault("orientation", cfg.orientation)
        logical, panel, page, n, levels = await render.render(cfg, http, state, dash, 0)
        logical.save(out / f"{name}.png")
        data = render.pack(panel, levels)
        assert len(data) == (144000 if levels else 48000)
        if levels:  # decode the planes and compare with the panel image
            bw, lsb, msb = (Image.frombytes("1", (800, 480), data[k * 48000:(k + 1) * 48000]) for k in range(3))
            lv = sorted(levels)
            lp, mp, pp = lsb.load(), msb.load(), panel.load()
            for x, y in [(i * 37 % 800, i * 53 % 480) for i in range(4000)]:
                idx = (1 if mp[x, y] else 0) * 2 + (1 if lp[x, y] else 0)
                assert lv[idx] == pp[x, y], (x, y, idx, pp[x, y])
        print(name, "pages:", n, "format:", "gray4" if levels else "bw")
    # 12-hour times
    cfg.settings["clock"] = "12"
    for tid in ("weather", "reading"):
        dash = resolve_dashboard({"template": tid}, cfg.settings)
        dash.setdefault("orientation", cfg.orientation)
        logical, *_ = await render.render(cfg, http, state, dash, 0)
        logical.save(out / f"{tid}-12h.png")
    cfg.settings["clock"] = "24"
    print("12-hour weather and reading drawn")
    # the weather drawn ahead: five hours after the fetch, and tomorrow's page
    dash = resolve_dashboard({"template": "weather"}, cfg.settings)
    ctx = render.make_context(cfg, http, state, 0, dash, absolute=True)
    items = await render.fetch_all(dash, ctx)
    ctx.now = ctx.now + timedelta(hours=5)
    render.draw(dash, items, ctx, render.tone_levels(cfg), side=("previous", "next")).save(out / "weather-ahead.png")
    # the screen after the last Daily Review highlight
    from inkdash.canvas import Canvas
    w = plugins.REGISTRY["readwise_highlight"]({"source": "review"})
    rctx = render.make_context(cfg, http, state, 0, {}, absolute=True)
    data = await w.fetch(rctx)
    c = Canvas(800, 480, render.tone_levels(cfg))
    w.draw_done(c, data, rctx)
    c.img.save(out / "review-done.png")
    print("weather-ahead, review-done drawn")
    await http.close()


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parents[1] / "samples")))
