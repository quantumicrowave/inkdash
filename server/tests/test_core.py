"""End-to-end checks of the server with canned API responses (no network).

    python tests/test_core.py
"""
import json
from zoneinfo import ZoneInfo
import os
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

CFG = tempfile.mkdtemp(prefix="inkdash-core-")
os.environ["INKDASH_CONFIG"] = CFG
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

# a configuration as the web UI writes it
os.environ.setdefault("TZ", "Europe/Madrid")
Path(CFG, "dashboards").mkdir(parents=True)
Path(CFG, "settings.yaml").write_text("""slots: [weather, reading, highlights, art]
rotations: {morning: {name: Morning, dashboards: [review], minutes: {review: 60}}}
day: [{at: "07:00", rotation: morning}, {at: "09:00", rotation: null}]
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

    # ---- the day: rotations and the parts of the day
    def plan(rotations, day, **extra):
        A.cfg.save_settings(A.cfg.settings | {"rotations": rotations, "day": day} | extra)
    MORNING = {"name": "Morning", "dashboards": ["review"], "minutes": {"review": 30}}
    REST = {"name": "Rest", "dashboards": ["highlights", "art"], "minutes": {"highlights": 60, "art": 60}}
    plan({"morning": MORNING, "rest": REST}, [{"at": "07:00", "rotation": "morning"}, {"at": "09:00", "rotation": "rest"}],
         device=A.cfg.device | {"sync_times": ["06:00", "12:00", "18:00"]})
    tz = A._now().tzinfo
    day = datetime(2026, 12, 18, tzinfo=tz)
    t = schedule.turn_at(A.cfg, day.replace(hour=7, minute=45))
    check(t.dashboard == "review" and t.visit == 1, f"07:45 is the review's 2nd turn: {t}")
    check(not t.advance and schedule.item_for("daily", t, 5, 0) is None, "the Daily Review stays by default")
    plan({"morning": MORNING | {"stay": []}, "rest": REST}, A.cfg.settings["day"])
    t = schedule.turn_at(A.cfg, day.replace(hour=7, minute=45))
    check(t.advance and schedule.item_for("daily", t, 5, 0) == 1, "...and moves on when not in `stay`")
    plan({"morning": MORNING | {"stay": ["review"]}, "rest": REST}, A.cfg.settings["day"])
    t1 = schedule.turn_at(A.cfg, day.replace(hour=10, minute=5))
    t2 = schedule.turn_at(A.cfg, day.replace(hour=11, minute=5))
    t3 = schedule.turn_at(A.cfg, day.replace(hour=12, minute=5))
    check((t1.dashboard, t2.dashboard, t3.dashboard) == ("art", "highlights", "art"), "the rest alternates hourly")
    check(t3.day_visit == t1.day_visit + 1, "art moves on one item each time it comes round")
    t_night = schedule.turn_at(A.cfg, day.replace(hour=3))
    check(t_night is not None and t_night.dashboard in ("art", "highlights"), "the 09:00 part runs through the night")
    check(schedule.next_sync(A.cfg, day.replace(hour=12, minute=30)).hour == 18, "next sync 18:00")
    check(schedule.next_sync(A.cfg, day.replace(hour=19)).hour == 6, "after 18:00 the next is 06:00")
    ch = schedule.changes(A.cfg, day.replace(hour=6), day.replace(hour=10))
    check([x.strftime("%H:%M") for x in ch] == ["07:00", "07:30", "08:00", "08:30", "09:00", "10:00"],
          f"changes: {[x.strftime('%H:%M') for x in ch]}")
    # one rotation in two parts carries on from the first part to the second
    plan({"rest": REST | {"minutes": {"art": 30, "highlights": 30}}},
         [{"at": "09:00", "rotation": "rest"}, {"at": "10:00", "rotation": None}, {"at": "14:00", "rotation": "rest"},
          {"at": "15:00", "rotation": None}])
    a1 = schedule.turn_at(A.cfg, day.replace(hour=9, minute=5))
    a2 = schedule.turn_at(A.cfg, day.replace(hour=14, minute=5))
    check(a1.dashboard == a2.dashboard == "highlights" and a2.day_visit == a1.day_visit + 1,
          f"the afternoon part picks up where the morning left off: {a1.day_visit} {a2.day_visit}")
    check(schedule.turn_at(A.cfg, day.replace(hour=12)) is None, "a part with nothing leaves the screen be")
    # each dashboard its own minutes: art 45, highlights the default 15 (a round is an hour)
    plan({"r": {"name": "R", "dashboards": ["highlights", "art"], "minutes": {"art": 45}}},
         [{"at": "10:00", "rotation": "r"}, {"at": "12:00", "rotation": None}])
    seq = [schedule.turn_at(A.cfg, day.replace(hour=10, minute=m)).dashboard for m in (0, 14, 15, 59)]
    seq.append(schedule.turn_at(A.cfg, day.replace(hour=11, minute=0)).dashboard)
    check(seq == ["highlights", "highlights", "art", "art", "highlights"], f"per-dashboard minutes: {seq}")
    ch = [x.strftime("%H:%M") for x in schedule.changes(A.cfg, day.replace(hour=9, minute=59), day.replace(hour=11, minute=20))]
    check(ch == ["10:00", "10:15", "11:00", "11:15"], f"changes follow them: {ch}")
    check(schedule.turn_at(A.cfg, day.replace(hour=11, minute=5)).visit == 1, "second round")
    plan({"morning": MORNING | {"stay": ["review"]}, "rest": REST},
         [{"at": "07:00", "rotation": "morning"}, {"at": "09:00", "rotation": "rest"}])
    try:
        plan({}, [{"at": "07:00", "rotation": "nope"}])
        check(False, "a part with an unknown rotation should be refused")
    except Exception as e:
        check("nope" in str(e), str(e))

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
    # ---- what the next sync changes on the X4
    ns = c.get("/api/next-sync").json()
    check(not ns["first"] and isinstance(ns["download"]["frames"], int) and ns["plan"], f"next sync preview: {ns.get('download')}")
    s0 = A.cfg.settings
    A.cfg.save_settings(s0 | {"device": s0["device"] | {"manual_hold_minutes": 9}})
    ns = c.get("/api/next-sync").json()
    check({"what": "hold", "from": 5, "to": 9} in ns["settings"], f"a setting change shows: {ns['settings']}")
    A.cfg.save_settings(s0)
    m = c.get("/api/device/manifest", params={"fw": "1.9.0"}, headers=H).text
    parts = [l for l in m.splitlines() if l.startswith("r ")]
    check(parts and all(l.count("|") == 3 and l.isascii() and len(l) < 320 for l in parts),
          f"the day's parts go to the X4: {parts[:1]}")
    check(A._x4_text("Café | Été\n") == "Cafe / Ete", "text the X4 draws is plain ASCII, without its separator")
    r0 = A._review_done
    async def _no():
        return False
    check(c.post("/api/device/review-done").status_code in (401, 403), "review-done needs the token")
    check(c.post("/api/device/review-done", headers=H).status_code == 200, "the X4 says the review is done")
    A._review_done = _no
    check(c.post("/api/device/review-done", headers=H).status_code == 502, "Readwise down: the next sync tells it")
    A._review_done = r0

    # ---- a rebuild with nothing changed keeps the frames it has
    import asyncio as _aio
    from inkdash import sync as _sync
    _aio.run(_sync.build(A.cfg, A.http, A.state))
    _sync._full_next = False
    _aio.run(_sync.build(A.cfg, A.http, A.state))
    n = sum(1 for d in A.state("sync")["manifest"]["dashboards"] if d)
    check(_sync.progress.get("reused") == n, f"unchanged dashboards reused: {_sync.progress.get('reused')} of {n}")
    before = {d["id"]: d["keys"] for d in A.state("sync")["manifest"]["dashboards"] if d}
    _sync.mark_dirty()
    _aio.run(_sync.build(A.cfg, A.http, A.state))
    after = {d["id"]: d["keys"] for d in A.state("sync")["manifest"]["dashboards"] if d}
    check(before == after, "a full redraw gives unchanged screens the same keys: nothing to download again")
    d0 = day.replace(hour=18, minute=5)
    check(schedule.horizon(A.cfg, d0) >= schedule.next_sync(A.cfg, d0, 3), "the plan outlasts two failed syncs")
    _sync.mark_dirty()

    # ---- backup and restore
    import io as _bio, zipfile as _zip
    r = c.get("/api/backup")
    z = _zip.ZipFile(_bio.BytesIO(r.content))
    check("settings.yaml" in z.namelist() and any(n.startswith("dashboards/") for n in z.namelist())
          and "secrets.yaml" not in z.namelist(), f"backup: {z.namelist()[:6]}")
    before = A.cfg.settings["device"]["manual_hold_minutes"]
    A.cfg.save_settings(A.cfg.settings | {"device": A.cfg.settings["device"] | {"manual_hold_minutes": 33}})
    r = c.post("/api/restore", files={"file": ("b.zip", r.content, "application/zip")})
    check(r.status_code == 200 and A.cfg.settings["device"]["manual_hold_minutes"] == before, f"restored: {r.text}")
    bad = _bio.BytesIO()
    with _zip.ZipFile(bad, "w") as zz:
        zz.writestr("inkdash-backup.json", "{}"); zz.writestr("settings.yaml", "day: [{at: '25:00'}]")
    r = c.post("/api/restore", files={"file": ("b.zip", bad.getvalue(), "application/zip")})
    check(r.status_code == 400 and A.cfg.settings["device"]["manual_hold_minutes"] == before, "a bad backup changes nothing")

    # ---- planned wakes checked against the X4's log
    dev = A.state("device")
    t0 = int(time.time()) - 5000
    dev["prev_sent"] = {"at": t0, "wakes": [t0 + 600, t0 + 1200, t0 + 1800]}
    dev["sent"] = dict(dev.get("sent") or {}) | {"at": t0 + 4000}
    dev.save()
    logtxt = f"{t0 + 605} timer, no WiFi: showed dashboard 2 item 3\n{t0 + 1560} started: crash, firmware 1.12.0\n{t0 + 1790} timer, no WiFi: nothing to change: next wake in 9 min\n"
    c.post("/api/device/log", content=logtxt, headers=H)
    wc = c.get("/api/status").json()["device"]["wake_check"]
    check(wc["planned"] == 3 and wc["missed"] == 1 and wc["first_missed"] == t0 + 1200 and len(wc["restarts"]) == 1,
          f"missed wakes and restarts found: {wc}")
    check("sent" not in c.get("/api/status").json()["device"], "status stays small")
    # a log that starts later than the plan says nothing about the wakes before it
    c.post("/api/device/log", content=f"{t0 + 1790} timer, no WiFi: showed dashboard 1 item 1\n", headers=H)
    wc = c.get("/api/status").json()["device"]["wake_check"]
    check(wc["planned"] == 1 and wc["missed"] == 0, f"wakes older than the log aren't missed: {wc}")

    # the X4 says its card is full; the next sync without trouble clears it
    dev["sent"] = {"at": time.time()}
    dev.save()
    c.post("/api/device/log", content=f"{int(time.time())} SD card full: 12 frames couldn't be saved\n", headers=H)
    check(c.get("/api/status").json()["device"]["sd_problem"] == "full", "a full SD card is noticed")
    dev["sent"] = {"at": time.time() + 600}
    c.post("/api/device/log", content=f"{int(time.time())} SD card full: 12 frames couldn't be saved\n", headers=H)
    check(not c.get("/api/status").json()["device"]["sd_problem"], "and forgotten once it isn't")
    dev["sent"] = {"at": time.time()}

    # firmware newer than the server waits for it
    class Rel:
        async def json(self, *a, **k):
            return [{"tag_name": f"firmware-v{v}", "assets": [{"name": "x.bin", "browser_download_url": v}]} for v in ("99.0.0", A.VERSION, "1.2.0")]
    rel = _aio.run(A.firmware.latest_release(A.cfg, Rel()))
    check(rel["version"] == A.VERSION and rel["held"] == "99.0.0", f"no firmware ahead of the server: {rel}")

    # ---- photos: lists of Immich albums (canned Immich 3 API)
    A.cfg.save_secrets({"immich_url": "http://immich:2283", "immich_key": "k"})
    conn = c.get("/api/connections", params={"force": 1}).json()
    check(conn["immich"]["ok"], f"Immich connects: {conn['immich']}")
    r = c.put("/api/photos/lists", json={"lists": {"lisbon": {"name": "Lisbon", "albums": ["album-1"], "order": "oldest"}}})
    check(r.status_code == 200, r.text)
    g = c.get("/api/photos/assets", params={"list": "lisbon"}).json()
    check(g["count"] == 3 and g["items"][0]["label"]["title"] == "Lisbon, Portugal", f"an album's photos: {g}")
    c.put("/api/photos/item", json={"list": "lisbon", "asset": g["items"][0]["id"], "item": {}, "hidden": True})
    check(c.get("/api/photos/assets", params={"list": "lisbon"}).json()["count"] == 2, "a photo left out")
    r = c.post("/api/dashboards", json={"template": "immich"})
    check(c.get(f"/api/preview/{r.json()['id']}.png").headers.get("X-Page-Count") == "2", "a photos dashboard plays the list")
    pid = r.json()["id"]
    c.patch(f"/api/dashboards/{pid}", json={"side": ["hide", "next"]})
    check(c.get(f"/api/preview/{pid}.png").headers["X-Side"] == "hide,next", "photos can have a hide button")
    A.cfg.save_settings(A.cfg.settings | {"slots": A.cfg.settings["slots"][:3] + [pid]})
    for _ in range(30):
        m = c.get("/api/device/manifest", params={"fw": "1.13.0"}, headers=H)
        if m.status_code == 200:
            break
        time.sleep(2)
    man = A.state("sync")["manifest"]
    d = next(x for x in man["dashboards"] if x and x["id"] == pid)
    before = len(A.cfg.photo_lists["lisbon"].get("hidden") or [])
    c.get("/api/device/manifest", params={"fw": "1.13.0", "hidden": d["keys"][0]}, headers=H)
    check(len(A.cfg.photo_lists["lisbon"].get("hidden") or []) == before + 1 and d["ids"][0] in A.cfg.photo_lists["lisbon"]["hidden"],
          "a photo hidden on the X4 leaves its list")
    check(c.put("/api/photos/lists", json={"lists": {"x": {"order": "sideways"}}}).status_code == 400, "bad list refused")
    # Immich down for a while: the X4 keeps its photos, not an error page
    man = _aio.run(_sync.build(A.cfg, A.http, A.state))
    had = next(x for x in man["dashboards"] if x and x["id"] == pid)["keys"]
    real_list = A.photos.list_assets

    async def down(*a, **k):
        raise ValueError("can't reach http://immich")
    A.photos.list_assets = down
    A.render.CACHE.entries.clear()
    _sync.mark_dirty()
    man = _aio.run(_sync.build(A.cfg, A.http, A.state))
    check(had and next(x for x in man["dashboards"] if x and x["id"] == pid)["keys"] == had, "Immich down: the photos stay")
    A.photos.list_assets = real_list
    A.render.CACHE.entries.clear()
    _sync.mark_dirty()
    # the wakes to expect: only when the screen changes
    check(A._wakes(["c 1 100 0", "w 100 1", "w 200 2", "c 2 300 4"], datetime.fromtimestamp(150)) == [200, 300], "planned wakes")
    # a photo tuned on its own; the rest follow the list's defaults
    lists = c.get("/api/photos").json()["lists"]
    lists["lisbon"]["defaults"] = {"fit": "cover", "caption": "none"}
    c.put("/api/photos/lists", json={"lists": lists})
    aid = g["items"][1]["id"]
    r = c.put("/api/photos/item", json={"list": "lisbon", "asset": aid, "item": {"fit": "cover", "caption": "below", "crop": [0, 0, .5, .5], "title": "Alfama"}})
    check(r.json()["item"]["caption"] == "below" and A.cfg.photo_lists["lisbon"]["photos"][aid] == {"caption": "below", "crop": [0, 0, .5, .5], "title": "Alfama"},
          f"only what differs is kept: {A.cfg.photo_lists['lisbon'].get('photos')}")
    g = c.get("/api/photos/assets", params={"list": "lisbon"}).json()
    one = next(x for x in g["items"] if x["id"] == aid)
    check(one["label"]["title"] == "Alfama" and one["changed"], "its own title")
    check(c.post("/api/photos/render.png", json={"list": "lisbon", "asset": aid, "item": {"dither": "none"}}).status_code == 200, "editor render")

    # On this day: always there, today's photos from earlier years, the whole library
    lists = c.get("/api/photos").json()["lists"]
    check(list(lists) == ["lisbon", "on-this-day"], f"On this day comes with the lists: {list(lists)}")
    check(c.put("/api/photos/lists", json={"lists": lists | {"memories": {"name": "M", "source": "on-this-day"}}}).status_code == 400,
          "only one On this day")
    c.put("/api/photos/lists", json={"lists": {"lisbon": lists["lisbon"]}})
    check("on-this-day" in A.cfg.photo_lists and list(A.cfg.album_lists) == ["lisbon"], "it can't be deleted")
    r = c.post("/api/dashboards", json={"template": "on-this-day"})
    od = r.json()["id"]
    r = c.get(f"/api/preview/{od}.png")
    check(r.status_code == 200 and r.headers.get("X-Page-Count") == "1", f"its own dashboard: {dict(r.headers)}")
    check(A._photo_list_of(od) == "on-this-day" and A._photo_list_of(pid) == "lisbon", "each hides from its own list")

    class Quiet:  # nothing on the day itself, one photo two days off
        async def json(self, url, body=None, **kw):
            one = body["takenAfter"][:10] != body["takenBefore"][:10] and body["takenAfter"] < "2020"
            return {"assets": {"items": [{"id": "near"}] if one and body["takenAfter"] > "2019" else []}}
    from inkdash import photos as _ph
    _ph._days.clear()
    near = _aio.run(_ph.on_this_day(A.cfg, Quiet(), datetime(2026, 12, 22).date()))
    _ph._days.clear()
    check([x["id"] for x in near] == ["near"], f"a day with no photos shows the days around it: {near}")

    # no photos at all: a quiet page, not an error
    A.render.CACHE.entries.clear()
    real, _ph.on_this_day = _ph.on_this_day, lambda *a, **k: _aio.sleep(0, [])
    r = c.get(f"/api/preview/{od}.png")
    ctx = A.render.make_context(A.cfg, A.http, A.state, 0, A.cfg.get_dashboard(od), absolute=True)
    entry = _aio.run(A.render.fetch_all(A.cfg.get_dashboard(od), ctx))[0][3]
    check(r.status_code == 200 and entry.error is None and entry.data["asset"] is None, f"no photos today: {entry.error}")
    _ph.on_this_day = real
    A.render.CACHE.entries.clear()

    # lists from before the split: converted once, with what was hidden and edited
    from inkdash import config as C
    import yaml as _y
    keepf, keepd = C.PHOTO_LISTS_FILE.read_text(), C.DASH_DIR / "old-day.yaml"
    C.PHOTO_LISTS_FILE.write_text(_y.safe_dump({"lists": {"lisbon": {"name": "Lisbon", "albums": ["album-1"]},
        "memories": {"name": "On this day", "source": "on-this-day", "hidden": ["h1"], "photos": {"p1": {"fit": "cover"}},
                     "defaults": {"caption": "below"}}}}))
    keepd.write_text("template: immich\nname: Years ago\nvariables: {list: memories}\n")
    (C.DASH_DIR / "old-own.yaml").write_text("name: Own\ngrid: [1, 1]\nwidgets: [{type: immich, options: {list: memories}}]\n")
    (C.DASH_DIR / "old-album.yaml").write_text("template: immich\nvariables: {list: lisbon}\n")
    A.cfg.split_on_this_day()
    A.cfg.reload(force=True)
    day_l = A.cfg.photo_lists["on-this-day"]
    check(day_l["hidden"] == ["h1"] and day_l["photos"] == {"p1": {"fit": "cover"}} and day_l["defaults"] == {"caption": "below"}
          and list(A.cfg.album_lists) == ["lisbon"], f"the old list converts: {A.cfg.photo_lists}")
    check(A.cfg.raw["old-day"]["template"] == "on-this-day" and A.cfg.get_dashboard("old-day")["name"] == "Years ago"
          and A.cfg.get_dashboard("old-own")["widgets"][0]["type"] == "on_this_day"
          and A.cfg.raw["old-album"]["template"] == "immich", "and the dashboards that play it")
    for n in ("old-day", "old-own", "old-album"):
        (C.DASH_DIR / f"{n}.yaml").unlink()
    C.PHOTO_LISTS_FILE.write_text(keepf)
    A.cfg.reload(force=True)
    g = c.get("/api/photos/assets", params={"list": "on-this-day"}).json()
    check(g["count"] == 1 and g["items"][0]["label"]["title"] == "Porto, Portugal", f"photos from this day in 2019: {g}")

    # ---- side buttons chosen per dashboard
    c.patch("/api/dashboards/art", json={"side": ["random", "next"]})
    r = c.get("/api/preview/art.png")
    check(r.headers["X-Side"] == "random,next", f"side buttons: {r.headers['X-Side']}")
    check(c.patch("/api/dashboards/art", json={"side": ["jump", "next"]}).status_code == 400, "unknown action refused")
    c.patch("/api/dashboards/art", json={"side": ["hide", "next"]})
    check(c.get("/api/preview/art.png").headers["X-Side"] == "previous,next", "hiding is only for highlights")
    c.patch("/api/dashboards/art", json={"side": None})

    # ---- importing artworks from a CSV
    async def fake_download(client, url):
        if "broken" in url:
            raise ValueError("example.org answered 404")
        return artlib.store_upload(url.rsplit("/", 1)[-1], buf.getvalue())
    real_download, artlib.download = artlib.download, fake_download
    csv_text = ('file name,artist,year,location,image,seen\n'
                '"Impression, Sunrise",[[Claude Monet]],1872,[[Musée Marmottan Monet]],![](https://thumb.wikimedia.org/x/sunrise.png),false\n'
                'Lost,[[Nobody]],1900,Nowhere,![](https://example.org/broken.png),false\n')
    r = c.post("/api/art/import?collection=mine", files={"file": ("Paintings.csv", csv_text.encode(), "text/csv")}).json()
    check(r["added"] == 1 and len(r["failed"]) == 1, f"import: {r}")
    a = A.cfg.art["artworks"][r["ids"][0]]
    check(a["title"] == "Impression, Sunrise" and a["artist"] == "Claude Monet" and a["place"] == "Musée Marmottan Monet"
          and r["ids"][0] in A.cfg.collections["mine"]["items"], f"labelled and in the collection: {a}")
    r = c.post("/api/art/import", files={"file": ("Paintings.csv", csv_text.encode(), "text/csv")}).json()
    check(r["skipped"] == 1 and r["added"] == 0, "already there: skipped")
    xl = 'Título;Title;Artist;Url\r\nx;Las señoritas;Picasso;https://example.org/a.png\r\ny;Nada;Nadie;\r\n'.encode("cp1252")
    r = c.post("/api/art/import", files={"file": ("e.csv", xl, "text/csv")}).json()
    check(r["added"] == 1 and r["no_link"] == 1 and A.cfg.art["artworks"][r["ids"][0]]["title"] == "Las señoritas", f"Excel's CSV: {r}")
    r = c.post("/api/art/import", files={"file": ("e.csv", b"a,b\n1,2\n", "text/csv")})
    check(r.status_code == 400 and "a, b" in r.text, f"no image column: {r.text}")
    artlib.download = real_download

print(f"core checks passed: {ok}")
