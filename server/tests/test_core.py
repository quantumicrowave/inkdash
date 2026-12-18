"""End-to-end checks of the server with canned API responses (no network).

    python tests/test_core.py
"""
import json
from zoneinfo import ZoneInfo
import os
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

CFG = tempfile.mkdtemp(prefix="inkdash-core-")
os.environ["INKDASH_CONFIG"] = CFG
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

# a configuration as the web UI writes it
os.environ.setdefault("TZ", "Europe/Madrid")
Path(CFG, "dashboards").mkdir(parents=True)
Path(CFG, "settings.yaml").write_text("""slots: [weather, reading, highlights, art]
timeline:
  - {from: "07:00", to: "09:00", dashboards: [review], minutes: {review: 60}}
""")
for name, body in {"weather": "template: weather\nvariables: {place: {name: Madrid, latitude: 40.4, longitude: -3.7}}\n",
                   "reading": "template: reading\n", "highlights": "template: highlights\n", "art": "template: art\n",
                   "review": "template: review\nname: Morning review\n",
                   "mine": "name: Mine\ngrid: [1, 1]\nwidgets: [{type: text}]\n"}.items():
    Path(CFG, "dashboards", f"{name}.yaml").write_text(body)

import render_samples  # noqa: E402,F401  (installs the canned API responses)
from fastapi.testclient import TestClient  # noqa: E402

from inkdash import app as A  # noqa: E402
from inkdash import schedule  # noqa: E402

ok = 0


def check(cond, what):
    global ok
    assert cond, what
    ok += 1


with TestClient(A.app) as c:
    A.cfg.save_secrets({"readwise_token": "x"})
    check(A.cfg.get_dashboard("reading")["name"] == "Readwise Books", "template names")
    check(A.cfg.get_dashboard("review")["name"] == "Morning review", "a name of your own")

    # ---- timeline maths
    A.cfg.save_settings(A.cfg.settings | {"timeline": [
        {"from": "07:00", "to": "09:00", "dashboards": ["review"], "minutes": {"review": 30}},
        {"from": "09:00", "to": "07:00", "dashboards": ["highlights", "art"], "minutes": {"highlights": 60, "art": 60}}],
        "device": A.cfg.device | {"sync_times": ["06:00", "12:00", "18:00"]}})
    tz = A._now().tzinfo
    day = datetime(2026, 12, 18, tzinfo=tz)
    t = schedule.turn_at(A.cfg, day.replace(hour=7, minute=45))
    check(t.dashboard == "review" and t.visit == 1, f"07:45 is the review's 2nd turn: {t}")
    check(not t.advance and schedule.item_for("daily", t, 5, 0) is None, "the Daily Review stays by default")
    A.cfg.save_settings(A.cfg.settings | {"timeline": [dict(A.cfg.settings["timeline"][0], stay=[])]
                                          + A.cfg.settings["timeline"][1:]})
    t = schedule.turn_at(A.cfg, day.replace(hour=7, minute=45))
    check(t.advance and schedule.item_for("daily", t, 5, 0) == 1, "...and moves on when not in `stay`")
    A.cfg.save_settings(A.cfg.settings | {"timeline": [dict(A.cfg.settings["timeline"][0], stay=["review"])]
                                          + A.cfg.settings["timeline"][1:]})
    t1 = schedule.turn_at(A.cfg, day.replace(hour=10, minute=5))
    t2 = schedule.turn_at(A.cfg, day.replace(hour=11, minute=5))
    t3 = schedule.turn_at(A.cfg, day.replace(hour=12, minute=5))
    check((t1.dashboard, t2.dashboard, t3.dashboard) == ("art", "highlights", "art"), "block 2 alternates hourly")
    check(t3.day_visit == t1.day_visit + 1, "art moves on one item each time it comes round")
    t_night = schedule.turn_at(A.cfg, day.replace(hour=3))
    check(t_night is not None and t_night.block == 1, "the 09:00-07:00 block covers the night")
    check(schedule.next_sync(A.cfg, day.replace(hour=12, minute=30)).hour == 18, "next sync 18:00")
    check(schedule.next_sync(A.cfg, day.replace(hour=19)).hour == 6, "after 18:00 the next is 06:00")
    ch = schedule.changes(A.cfg, day.replace(hour=6), day.replace(hour=10))
    check([x.strftime("%H:%M") for x in ch] == ["07:00", "07:30", "08:00", "08:30", "09:00", "10:00"],
          f"changes: {[x.strftime('%H:%M') for x in ch]}")

    # each dashboard its own minutes: art 45, highlights the default 15 (a round is an hour)
    old_tl = A.cfg.settings["timeline"]
    A.cfg.save_settings(A.cfg.settings | {"timeline": [{"from": "10:00", "to": "12:00", "dashboards": ["highlights", "art"],
                                                       "minutes": {"art": 45}}]})
    seq = [schedule.turn_at(A.cfg, day.replace(hour=10, minute=m)).dashboard for m in (0, 14, 15, 59)]
    seq.append(schedule.turn_at(A.cfg, day.replace(hour=11, minute=0)).dashboard)
    check(seq == ["highlights", "highlights", "art", "art", "highlights"], f"per-dashboard minutes: {seq}")
    ch = [x.strftime("%H:%M") for x in schedule.changes(A.cfg, day.replace(hour=9, minute=59), day.replace(hour=11, minute=20))]
    check(ch == ["10:00", "10:15", "11:00", "11:15"], f"changes follow them: {ch}")
    check(schedule.turn_at(A.cfg, day.replace(hour=11, minute=5)).visit == 1, "second round")
    A.cfg.save_settings(A.cfg.settings | {"timeline": old_tl})

    # ---- the manifest
    H = {"Authorization": f"Bearer {A.cfg.secret('device_token')}"}
    r = c.get("/api/device/manifest", params={"fw": "1.9.0", "bat": 80}, headers=H)
    while r.status_code == 503:
        time.sleep(1)
        r = c.get("/api/device/manifest", params={"fw": "1.9.0", "bat": 80}, headers=H)
    check(r.status_code == 200, r.text[:200])
    lines = r.text.splitlines()
    kv = dict(x.split("=", 1) for x in lines if "=" in x and not x[1:2] == " ")
    check(int(kv["sync"]) > time.time(), "sync time in the future")
    d_lines = [x.split() for x in lines if x.startswith("d ")]
    by_name = {x[7]: x for x in d_lines}
    check(by_name["Readwise%20Highlights"][4:6] == ["hide", "next"], "highlights side")
    check(by_name["Morning%20review"][4:6] == ["previous", "review"], "review side")
    check(by_name["Weather"][4:6] == ["previous", "next"] and by_name["Weather"][2] == "2", "weather: 3 days, the canned forecast has 3 (one kept back for after midnight)")
    review_n = by_name["Morning%20review"][1]
    check(any(x.startswith(f"e {review_n} ") for x in lines), "review has its done screen")
    weather_n = by_name["Weather"][1]
    check(sum(1 for x in lines if x.startswith(f"v {weather_n} 0 ")) >= 3, "weather drawn ahead")
    check(any(x.startswith("w ") for x in lines) and any(x.startswith("c ") for x in lines), "plan lines")
    s_lines = {x.split()[1] for x in lines if x.startswith("s ")}
    check(by_name["Readwise%20Highlights"][1] in s_lines and weather_n not in s_lines, "highlights stay where left; weather doesn't")
    # the review left at its 2nd highlight on the X4 carries on from there after the sync
    rv_keys = [x.split()[3] for x in lines if x.startswith(f"i {review_n} ")]
    r2 = c.get("/api/device/manifest", params={"fw": "1.9.0", "picks": f"{review_n}:{rv_keys[1]}:600"}, headers=H)
    now_c = [x.split() for x in r2.text.splitlines() if x.startswith(f"c {review_n} ")]
    check(now_c and now_c[0][3] == "1", f"review carries on at item 1: {now_c[:2]}")
    r2 = c.get("/api/device/manifest", params={"fw": "1.9.0"}, headers=H)
    now_c = [x.split() for x in r2.text.splitlines() if x.startswith(f"c {review_n} ")]
    check(now_c and now_c[0][3] == "1", "...also at the sync after (the server remembers)")
    keys = {x.split()[3] for x in lines if x.startswith("i ")} | {x.split()[4] for x in lines if x.startswith("v ")}
    for k in list(keys)[:3]:
        check(c.get(f"/api/device/item/{k}", headers=H).status_code == 200, "frame downloadable")

    # ---- hiding a highlight on the X4
    hl_n = by_name["Readwise%20Highlights"][1]
    hl_keys = [x.split()[3] for x in lines if x.startswith(f"i {hl_n} ")]
    before = int(by_name["Readwise%20Highlights"][2])
    r = c.get("/api/device/manifest", params={"fw": "1.9.0", "hidden": hl_keys[0]}, headers=H)
    time.sleep(2)
    r = c.get("/api/device/manifest", params={"fw": "1.9.0"}, headers=H)
    after = int({x.split()[7]: x.split() for x in r.text.splitlines() if x.startswith("d ")}["Readwise%20Highlights"][2])
    check(after == before - 1, f"hidden highlight left the rotation ({before} -> {after})")
    fav = lambda **kw: {"rules": json.dumps({"source": "favorites", "min_words": 6} | kw)}
    g = c.get("/api/highlights", params={"list": "favourites"}).json()
    check(g["hidden_here"] == 1 and len(g["items"]) == before, "grid shows the hidden one, marked")
    hid = next(x["id"] for x in g["items"] if x["hidden"])
    c.put(f"/api/highlights/{hid}", json={"hidden": False})
    g = c.get("/api/highlights", params={"list": "favourites"}).json()
    check(g["hidden_here"] == 0, "restored from the web UI")
    g = c.get("/api/highlights", params=fav(source="all", max_words=8)).json()
    check(g["count"] > 0 and all(x["words"] <= 8 for x in g["items"] if not x["left_out"]), "length filter")
    g = c.get("/api/highlights", params=fav(source="all")).json()
    why = sorted(x["left_out"] for x in g["items"] if x["left_out"])
    check(g["left_out"] == 4 and why == ["a duplicate", "only an image or a link", "only an image or a link",
                                         "too short (1 word)"], f"quality filter: {why}")
    check(not any("**" in x["text"] for x in g["items"]), "markdown cleaned")
    g = c.get("/api/highlights", params=fav(source="all", min_words=0)).json()
    check(g["left_out"] == 3, "Shortest 0 lets the short one through, never the image, link or duplicate")
    g = c.get("/api/highlights", params=fav(source="all", books=["middlemarch"])).json()
    check(g["count"] == 1 and g["items"][0]["title"] == "Middlemarch", "a list of one book (any case)")
    g = c.get("/api/highlights", params=fav(source="all", exclude_books=["Four Thousand Weeks"])).json()
    check(not any(x["title"] == "Four Thousand Weeks" for x in g["items"]), "leaving a book out")
    # a saved list, played by a dashboard
    lists = c.get("/api/highlight-lists").json()
    check(lists["books"] and lists["books"][0]["title"] == "Four Thousand Weeks", "books to pick from")
    r = c.put("/api/highlight-lists", json={"lists": lists["lists"] | {"middlemarch": {"name": "Middlemarch", "source": "all",
                                                                                      "books": ["Middlemarch"]}}})
    check(r.status_code == 200, r.text)
    c.patch("/api/dashboards/highlights", json={"name": "Readwise Highlights", "variables": {"list": "middlemarch"}})
    r = c.get("/api/preview/highlights.png")
    check(r.status_code == 200 and r.headers["X-Page-Count"] == "1", f"dashboard plays the list: {r.headers.get('X-Page-Count')}")
    check(c.put("/api/highlight-lists", json={"lists": {"x": {"source": "nope"}}}).status_code == 400, "bad list refused")

    # ---- a weather place chosen in the web UI
    r = c.patch("/api/dashboards/weather", json={"name": "Weather", "variables": {
        "place": {"name": "Oslo", "latitude": 59.91, "longitude": 10.75}, "units": "imperial", "days": 3}})
    check(r.status_code == 200, r.text[:200])
    w = next(x for x in A.cfg.get_dashboard("weather")["widgets"] if x["type"] == "weather")
    check(w["options"]["place"]["name"] == "Oslo" and w["options"]["units"] == "imperial", f"place saved: {w}")
    from inkdash import plugins as P
    wd = P.REGISTRY["weather"](w["options"])
    check(wd.place(None)["latitude"] == 59.91 and wd.units(None) == "imperial", "the widget uses them")

    # ---- 12-hour times
    A.cfg.save_settings(A.cfg.settings | {"clock": "12"})
    r = c.get("/api/device/settings", headers=H)
    check("syncs=6:00am 12:00pm 6:00pm" in r.text, f"X4 menu gets 12-hour sync times: {r.text}")
    from inkdash.plugins import clock
    check(clock("17:52", True) == "5:52pm" and clock("00:05", True) == "12:05am" and clock("17:52", False) == "17:52",
          "clock()")
    A.cfg.save_settings(A.cfg.settings | {"clock": "24"})

    # ---- art: one pool of artworks, collections pointing into it
    from inkdash import art as artlib
    import httpx, asyncio, io as _io
    from PIL import Image as _Image
    lib = c.get("/api/art").json()
    check(len(lib["artworks"]) == 10 and len(lib["collections"]["classics"]["items"]) == 10, "the classics come with inkdash")
    wave = lib["artworks"]["the-great-wave"]
    check(wave["place"].startswith("The Metropolitan") and wave["year"], "with their labels")
    check(c.post("/api/art/render.png?w=400&h=240", json={"id": "the-great-wave"}).status_code == 200, "art renders")
    check(c.post("/api/art/render.png?w=400&h=240", json={"artwork": {"id": "the-great-wave", "dither": "none"}}).status_code == 200,
          "and with unsaved changes")
    buf = _io.BytesIO(); _Image.new("RGB", (64, 48), "gray").save(buf, "PNG")
    r = c.post("/api/art/upload?collection=classics", files={"file": ("My Photo!.png", buf.getvalue(), "image/png")})
    aid = r.json()["id"]
    lib = c.get("/api/art").json()
    check(lib["artworks"][aid]["file"] == "uploads/My Photo_.png" and aid in lib["collections"]["classics"]["items"],
          f"upload kept and in the collection: {aid}")
    check(c.post("/api/art/upload", files={"file": ("x.png", b"not a picture", "image/png")}).status_code == 400,
          "a file that isn't a picture is refused")
    r = c.put(f"/api/art/artworks/{aid}", json={"title": "Mine", "place": "My living room", "crop": [0, 0, .5, .5], "file": "x"})
    check(r.json()["artwork"] == {"file": "uploads/My Photo_.png", "title": "Mine", "place": "My living room",
                                  "crop": [0, 0, .5, .5]}, "label and crop saved, the file kept")
    def handler(req):
        if req.url.path.endswith(".jpg"):
            return httpx.Response(200, content=buf.getvalue(), headers={"content-type": "image/png"})
        return httpx.Response(200, text="<html>a page</html>", headers={"content-type": "text/html"})
    mock = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    got = asyncio.run(artlib.download(mock, "https://example.org/art/Some%20Painting.jpg"))
    check(got == "uploads/Some Painting.jpg", f"a link is downloaded: {got}")
    try:
        asyncio.run(artlib.download(mock, "https://example.org/page"))
        check(False, "a web page link should be refused")
    except ValueError as e:
        check("web page" in str(e), str(e))
    # two collections share an artwork; deleting it takes it out of both, and its picture
    cols = lib["collections"] | {"mine": {"name": "Mine", "items": [aid, "the-great-wave"]}}
    c.put("/api/art/collections", json={"collections": cols})
    c.patch("/api/dashboards/art", json={"name": "Art", "variables": {"collection": "mine"}})
    check(c.get("/api/preview/art.png").headers["X-Page-Count"] == "2", "a dashboard plays a collection")
    c.delete(f"/api/art/artworks/{aid}")
    lib = c.get("/api/art").json()
    check(aid not in lib["artworks"] and lib["collections"]["mine"]["items"] == ["the-great-wave"]
          and not (artlib.UPLOADS / "My Photo_.png").exists(), "deleted from the pool, both collections and disk")

    # ---- the new dashboards
    for tid in ("sky", "air", "glance"):
        r = c.post("/api/dashboards", json={"template": tid})
        check(c.get(f"/api/preview/{r.json()['id']}.png").status_code == 200, f"{tid} renders")
    tp = {t["id"]: t for t in c.get("/api/templates").json()}
    check(tp["immich"]["needs"] == ["immich_url", "immich_key"] and tp["sky"]["color"] == "indigo", "gallery data")
    from inkdash.widgets import sky as _sky
    from datetime import date as _date, timezone as _tz
    sun = _sky.sun_day(_date(2026, 6, 21), 40.4168, -3.7038, ZoneInfo("Europe/Madrid"))
    check(sun["rise"].strftime("%H:%M") in ("06:44", "06:45") and sun["set"].strftime("%H:%M") in ("21:48", "21:49"),
          f"Madrid's longest day: {sun['rise']:%H:%M}-{sun['set']:%H:%M}")
    check(_sky.moon(datetime(2026, 12, 24, 1, 0, tzinfo=_tz.utc))["name"] == "Full moon", "full moon on 24 Dec 2026")

    # ---- logs
    check("attachment" in c.get("/api/logs", params={"download": 1}).headers.get("content-disposition", ""),
          "server log downloads")
    check("attachment" in c.get("/api/device-log", params={"download": 1}).headers.get("content-disposition", ""),
          "X4 log downloads")
    tl = c.get("/api/timeline/preview").json()
    check(len(tl["turns"]) > 10, "timeline preview")

print(f"core checks passed: {ok}")
