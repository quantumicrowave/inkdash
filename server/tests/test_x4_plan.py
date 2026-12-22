"""The server's plan, played by the X4's own code (firmware/src/plan.h, compiled here): at every
moment until the plan runs out, the X4 must show what the server says it shows, and wake for it.

    python tests/test_x4_plan.py        needs g++
"""
import asyncio
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIRMWARE = HERE.parents[1] / "firmware"
CFG = tempfile.mkdtemp(prefix="inkdash-x4-")
os.environ["INKDASH_CONFIG"] = CFG
os.environ.setdefault("TZ", "Europe/Madrid")
sys.path[:0] = [str(HERE.parent), str(HERE)]

Path(CFG, "dashboards").mkdir(parents=True)
Path(CFG, "secrets.yaml").write_text("readwise_token: x\nimmich_url: http://immich:2283\nimmich_key: k\ndevice_token: t\n")
Path(CFG, "photo-lists.yaml").write_text("split: true\nlists: {lisbon: {name: Lisbon, albums: [album-1], order: oldest}}\n")
Path(CFG, "settings.yaml").write_text("""slots: [weather, sky, review, reading]
rotations:
  morning: {name: Mañana, dashboards: [weather, review, reading], minutes: {weather: 20, review: 5, reading: 5}, stay: [review]}
  day: {name: "Art, highlights | photos", dashboards: [art, highlights, album], minutes: {art: 10, highlights: 10, album: 10}, stay: []}
  night: {name: Sleep, dashboards: [memories], minutes: {memories: 120}, stay: []}
day:
  - {at: "01:00", rotation: night}
  - {at: "06:00", rotation: morning}
  - {at: "09:00", rotation: day}
  - {at: "12:00", rotation: morning}
  - {at: "13:00", rotation: day}
  - {at: "20:00", rotation: null}
  - {at: "22:00", rotation: night}
""")
for name, template in {"weather": "weather", "sky": "sky", "review": "review", "reading": "reading", "art": "art",
                       "highlights": "highlights", "album": "immich", "memories": "on-this-day"}.items():
    Path(CFG, "dashboards", f"{name}.yaml").write_text(
        f"template: {template}\n" + ("variables: {list: lisbon}\n" if name == "album" else ""))

import render_samples  # noqa: E402,F401  (installs the canned API responses)
from fastapi.testclient import TestClient  # noqa: E402

from inkdash import app as A  # noqa: E402
from inkdash import schedule, sync  # noqa: E402


def main() -> None:
    if not shutil.which("g++"):
        sys.exit("needs g++")
    exe = Path(CFG, "test_plan")
    subprocess.run(["g++", "-std=c++20", f"-I{FIRMWARE / 'tests' / 'host'}", str(FIRMWARE / "tests" / "test_plan.cpp"),
                    "-o", str(exe)], check=True)
    H = {"Authorization": "Bearer t"}
    with TestClient(A.app) as c:
        man = asyncio.run(sync.build(A.cfg, A.http, A.state))
        r = c.get("/api/device/manifest", params={"fw": "test"}, headers=H)
        assert r.status_code == 200, r.text
        Path(CFG, "manifest.txt").write_text(r.text)
        assert max(len(line) for line in r.text.encode().splitlines()) < 320, "a line longer than the X4 reads"
        dashes = {d["id"]: d for d in man["dashboards"] if d}
        now = A._now()
        end = schedule.horizon(A.cfg, now)
        times, t = [], (now + timedelta(minutes=1)).replace(second=30, microsecond=0)
        while t < end:
            times.append(t)
            t += timedelta(minutes=1)
        out = subprocess.run([str(exe), str(Path(CFG, "manifest.txt")), *(str(int(t.timestamp())) for t in times)],
                             check=True, capture_output=True, text=True).stdout.splitlines()
        assert len(out) == len(times)
        rows = [line.split() for line in out]
        planned = midnight = 0
        for t, (_, n, k, key, _) in zip(times, rows, strict=True):
            tr = schedule.turn_at(A.cfg, t)
            if not tr:
                continue  # nothing planned: whatever was on stays
            d = dashes[tr.dashboard]
            want = schedule.item_for(d["rotates"], tr, len(d["keys"]), d["current"])
            assert int(n) == d["n"], f"{t:%a %H:%M}: the X4 shows dashboard {n}, the server says {tr.dashboard}"
            if want is not None:
                assert int(k) == want, f"{t:%a %H:%M} {tr.dashboard}: item {k} on the X4, {want} on the server"
            ahead = [v for v in d["variants"] if v[0] == int(k) and v[1] <= t.timestamp()]
            assert key == (max(ahead, key=lambda v: v[1])[2] if ahead else d["keys"][int(k)]), f"{t:%a %H:%M}: frame"
            midnight += tr.dashboard == "memories" and bool(ahead)
            planned += 1
        # it wakes soon after every change of screen
        for (t, n, k, key, wake), (t2, n2, k2, key2, _) in zip(rows, rows[1:]):
            if (n, k, key) != (n2, k2, key2):
                assert int(t) + int(wake) <= int(t2) + 80, f"{datetime.fromtimestamp(int(t2))}: asleep through a change"
        assert planned > 300 and midnight, (planned, midnight)
        # a photo of tomorrow's, hidden on the X4 after midnight, is that photo and not today's
        ahead = dashes["memories"]["ahead_ids"]
        assert ahead, "tomorrow has other photos"
        key, photo = next(iter(ahead.items()))
        c.get("/api/device/manifest", params={"fw": "test", "hidden": key}, headers=H)
        assert A.cfg.photo_lists["on-this-day"].get("hidden") == [photo], "the photo that was on screen is the one hidden"
        print(f"X4 plan checks passed: {planned} minutes, {midnight} with tomorrow's photos, {len(ahead)} photos sent ahead")


main()
