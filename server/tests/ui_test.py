"""Browser checks of the web UI against a server with canned Readwise, Open-Meteo and Immich
answers (from render_samples). Needs Playwright with Chromium:

    pip install playwright && playwright install chromium
    python tests/ui_test.py            # desktop and phone widths

Each step prints what it found; any failed check or JavaScript error stops with an error."""
from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SERVER = HERE.parent


def check(cond, what):
    print(("  ok   " if cond else "  FAIL ") + what)
    if not cond:
        raise AssertionError(what)


def start_server() -> tuple[subprocess.Popen, str]:
    cfg = Path(tempfile.mkdtemp(prefix="inkdash-ui-"))
    (cfg / "secrets.yaml").write_text("readwise_token: x\nimmich_url: http://immich:2283\nimmich_key: k\n")
    (cfg / "photo-lists.yaml").write_text("lists:\n  lisbon:\n    name: Lisbon\n    albums: [album-1]\n    order: oldest\n    hidden:\n"
        + "".join(f"    - 00000000-0000-4000-8000-{i:012d}\n" for i in range(300)))  # too long for a web address
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    code = textwrap.dedent(f"""
        import sys; sys.path[:0] = [{str(SERVER)!r}, {str(HERE)!r}]
        import render_samples, uvicorn
        from inkdash import app as A
        uvicorn.run(A.app, host="127.0.0.1", port={port}, log_level="warning")
    """)
    env = os.environ | {"INKDASH_CONFIG": str(cfg), "TZ": os.environ.get("TZ", "Europe/Madrid")}
    proc = subprocess.Popen([sys.executable, "-c", code], env=env)
    url = f"http://127.0.0.1:{port}/"
    for _ in range(60):
        try:
            socket.create_connection(("127.0.0.1", port), 0.5).close()
            break
        except OSError:
            time.sleep(0.5)
    return proc, url


async def run(url: str, width: int) -> None:
    from playwright.async_api import async_playwright
    print(f"-- {width} px wide")
    async with async_playwright() as p:
        b = await p.chromium.launch()
        ctx = await b.new_context(viewport={"width": width, "height": 900}, is_mobile=width < 700, has_touch=width < 700)
        pg = await ctx.new_page()
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        await pg.goto(url)
        await pg.wait_for_timeout(3500)
        tabs = await pg.locator("#tabs button").all_inner_texts()
        check(tabs == ["Dashboards", "Rotations", "Highlights", "Art", "Photos", "Device", "Connections"], f"tabs: {tabs}")

        # a new dashboard from the gallery, on front button 4
        await pg.click("#new-dash")
        await pg.wait_for_timeout(3500)
        check(await pg.locator(".gal-card").count() >= 8, "the gallery shows the templates")
        await pg.locator(".gal-card", has_text="Sky").first.click()
        await pg.click("#gal-add")
        await pg.wait_for_timeout(2500)
        await pg.select_option("#m-button", "3")
        await pg.click("#m-save")
        await pg.wait_for_timeout(2000)
        st = await pg.evaluate("fetch('/api/settings').then(r => r.json())")
        check(st["slots"][3] is not None and "sky" in st["slots"][3], f"Sky on button 4: {st['slots']}")

        # side buttons as a preset
        await pg.locator(".dash-row", has_text="Readwise Highlights").first.click()
        await pg.wait_for_timeout(2500)
        await pg.select_option("#m-side", "hide,random")
        await pg.click("#m-save")
        await pg.wait_for_timeout(2500)
        check("random" in (await pg.text_content("#side-legend")), "side buttons: discard and random")

        # rotations and the day
        await pg.click('[data-tab="rot"]')
        await pg.wait_for_timeout(2500)
        await pg.click("#pe-split")
        await pg.wait_for_timeout(1500)
        st = await pg.evaluate("fetch('/api/settings').then(r => r.json())")
        check(len(st["day"]) == 2, f"split the day: {st['day']}")
        await pg.select_option("#pe-rot", "+")
        await pg.wait_for_timeout(1200)
        await pg.locator("[data-rot] [data-addd]").last.select_option(index=1)
        await pg.wait_for_timeout(1500)
        st = await pg.evaluate("fetch('/api/settings').then(r => r.json())")
        check(len(st["rotations"]) == 2, f"a new rotation: {list(st['rotations'])}")
        await pg.locator("[data-rot] [data-rdel]").last.click()
        await pg.wait_for_timeout(1200)
        check(await pg.locator("#undo.on").count() == 1, "deleting offers Undo")
        await pg.locator("#undo button").click()
        await pg.wait_for_timeout(1500)
        st = await pg.evaluate("fetch('/api/settings').then(r => r.json())")
        check(len(st["rotations"]) == 2, "Undo brings the rotation back")
        bar = await pg.locator("#day-bar").bounding_box()
        await pg.mouse.click(bar["x"] + bar["width"] * 0.6, bar["y"] + bar["height"] / 2)
        await pg.wait_for_timeout(2000)
        check(":" in (await pg.inner_text("#toast")), "a click on the day shows what plays then")

        # art
        await pg.click('[data-tab="art"]')
        await pg.wait_for_timeout(3500)
        check(await pg.locator(".artitem").count() == 10, "the ten bundled artworks")
        await pg.click("#art-csv-open")
        async with pg.expect_download() as dl:
            await pg.click("#csv-example")
        text = Path(await (await dl.value).path()).read_text()
        check(text.startswith("title,artist,year,location,image"), "a CSV example to download")
        await pg.click("#csv-close")
        renders = []
        pg.on("request", lambda r: renders.append(r.url) if "art/render" in r.url else None)
        await pg.click("#art-select")
        await pg.wait_for_timeout(1000)
        for i in range(3):
            await pg.locator(".artitem").nth(i).click()
        check(await pg.locator(".artitem.picked").count() == 3 and not renders, "selecting doesn't reload pictures")
        await pg.click("#art-select")
        await pg.wait_for_timeout(800)
        await pg.locator(".artitem").first.click()
        await pg.wait_for_timeout(2000)
        check(not await pg.locator("#crop-box").is_visible(), "no crop box until Crop")
        await pg.click("#ae-crop")
        check(await pg.locator("#crop-box").is_visible(), "Crop shows it")
        await pg.click("#ae-next")
        await pg.wait_for_timeout(1500)
        check((await pg.text_content("#ae-pos")).startswith("2 of"), "› moves on")
        await pg.click("#ae-cancel")

        # highlights
        await pg.click('[data-tab="hl"]')
        await pg.wait_for_timeout(3000)
        views = await pg.locator("#hl-view button").all_inner_texts()
        check(views[0].startswith("Shown"), f"views: {views}")
        await pg.locator("[data-hl]").first.click()
        await pg.wait_for_timeout(2500)
        check("Hidden 1" in " ".join(await pg.locator("#hl-view button").all_inner_texts()), "a hidden highlight moves to Hidden")
        await pg.fill("#hl-q", "zzzz-nothing")
        await pg.wait_for_timeout(500)
        check("0 found" in await pg.text_content("#hl-count"), "search")
        await pg.fill("#hl-q", "")

        # photos
        urls = []
        pg.on("request", lambda r: urls.append(r.url))
        await pg.click('[data-tab="photos"]')
        await pg.wait_for_timeout(3000)
        check(await pg.locator("[data-photo]").count() == 3, "a photo list's photos")
        check(max(map(len, urls)) < 2000, f"web addresses stay short with 300 hidden photos: {max(map(len, urls))}")
        await pg.click("#pl-albums")
        await pg.wait_for_timeout(800)
        check(await pg.locator("[data-aw]").count() >= 1, "albums are chosen in a window")
        await pg.click("#aw-close")
        await pg.locator("[data-photo]").first.click()
        await pg.wait_for_timeout(2000)
        check(await pg.locator("#ae-a").is_hidden(), "the photo editor has no artist field")
        await pg.click("#ae-cancel")
        await pg.click('[data-pl="on-this-day"]')
        await pg.wait_for_timeout(2500)
        check(await pg.locator("[data-photo]").count() == 1 and await pg.locator("#pl-albums").count() == 0
              and await pg.locator("#pl-delete").is_hidden(), "On this day: its photos, no albums, no delete")

        # device and connections
        await pg.click('[data-tab="x4tab"]')
        await pg.wait_for_timeout(3500)
        check("Downloads" in await pg.inner_text("#next-sync"), "what the next sync changes")
        await pg.click('[data-tab="conn"]')
        await pg.wait_for_timeout(2000)
        await pg.locator('[data-conn="immich"] [data-conn-save]').click()
        await pg.wait_for_timeout(2500)
        check("connected" in await pg.inner_text('[data-conn="immich"] [data-status]'), "Immich checks out")

        check(not errors, f"no JavaScript errors {errors[:3]}")
        await b.close()


def main() -> None:
    try:
        import playwright  # noqa: F401
    except ImportError:
        print("Playwright isn't installed: skipping the browser checks")
        return
    widths = [int(w) for w in sys.argv[1:]] or [1400, 412]
    for w in widths:
        proc, url = start_server()  # a fresh configuration for each width
        try:
            asyncio.run(run(url, w))
        finally:
            proc.terminate()
            proc.wait()
    print("web UI checks passed")


if __name__ == "__main__":
    main()
