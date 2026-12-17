<p align="center"><img src="docs/icon.png" width="96" alt=""></p>

# inkdash

Server-rendered dashboards for the **Xteink X4**. A small container on your Unraid box draws every screen in the panel's four grays. The X4 wakes up, downloads one finished 800×480 frame, shows it and goes back to deep sleep. Dashboards, button assignments, the schedule and device settings are all edited in a web UI, and widgets are Python plugins you drop into a folder. Nothing gets rebuilt or reflashed when you change what's on the screen.

![example dashboards](docs/dashboards.png)

## What's in the box

**Dashboards** are one file each (`/config/dashboards/<id>.yaml`). Any four of them go on the X4's front buttons; the rest stay in your library and can still be scheduled. **Templates** (Today, Reading, Highlights, Daily review, Art, Weather, Agenda, Current book, Art and a quote) are previewed with your own data and copied into your library with one click.

| Widget | Shows |
|---|---|
| `header` | Day and date, location, X4 battery |
| `weather` | Open-Meteo (no key): now, range, wind, sunset, hourly strip with rain, the next two days, **what to wear** and **umbrella yes/maybe/no** |
| `ha_climate` | One compact line per room: temperature large, humidity small |
| `ha_sensors`, `ha_calendar`, `ha_template` | Any Home Assistant entities, calendars, or a Jinja template |
| `readwise_highlight` | One highlight, rotating by itself every N minutes, with **rules** for what to show when (Daily Review in the morning, favourites at night…) |
| `reading_session` | Your last Readwise Books session: book, time, progress, and the passages you highlighted during it |
| `readwise_book` | Current book: cover, progress, last session, summary |
| `reading_streak` | Month calendar of reading days (shaded by minutes, words or XP), streak, books vs. yearly goal |
| `art` | One artwork from a **collection**, tuned per artwork on the Art tab |
| `text`, `divider`, `image_url`, `device_status` | Odds and ends |

## 1. Server on Unraid

Every push to `main` builds `ghcr.io/quantumicrowave/inkdash:latest` (amd64 and arm64) and, when the firmware version changes, publishes a `firmware-v*` release.

1. Copy `deploy/unraid-template-inkdash.xml` to `/boot/config/plugins/dockerMan/templates-user/my-inkdash.xml`, then use *Docker → Add Container → inkdash*.
2. The template joins the `proxynet` network so SWAG can reach it by name; change that if your SWAG uses another network.
3. To update, use Unraid's *Check for updates*.

Or build on the server itself: `docker compose -f deploy/docker-compose.yml up -d --build`.

Everything lives in `/mnt/user/appdata/inkdash`:

```
settings.yaml       device, location, buttons, schedule   (Device and Schedule tabs)
dashboards/*.yaml   one file per dashboard                (Dashboards tab)
art/                collections.yaml + your own images    (Art tab)
secrets.yaml        tokens                                (Secrets tab)
plugins/            your widgets, hot-loaded
firmware/           firmware offered to the X4 over WiFi
data/               caches, Readwise mirrors, reading history, backups of every save
```

A v1 `config.yaml` is split into these files on first start.

Open `http://<unraid-ip>:8080`, add your Readwise token and Home Assistant URL and token on **Secrets**, set your city on **Device**, and you're done.

### SWAG

Copy `deploy/inkdash.subdomain.conf` to `/mnt/user/appdata/swag/nginx/proxy-confs/`. The X4's endpoints authenticate with the device token, so they keep working if you put the UI behind Authelia/Authentik. Without SSO, set the `INKDASH_UI_PASSWORD` variable on the container.

## 2. The X4

Flash once over USB. Take `inkdash-x4-<version>.bin` from the newest [firmware release](https://github.com/quantumicrowave/xteink-dashboard/releases), open a web flasher (`https://xteink.dve.al` or `https://crosspointreader.com/#flash-tools`) and choose *Custom .bin*. Or build it yourself: `cd firmware && ./scripts/get_sdk.sh && pio run -t upload`. Back up the stock firmware first if you might want it again: `esptool.py --chip esp32c3 read_flash 0x0 0x1000000 x4-stock.bin`.

On first boot the X4 opens a WiFi network named **inkdash-setup**. Join it, pick your WiFi, and enter the server URL and device token from the **Device** tab. Use the URL exactly as you open the web UI, including `https://` if it goes through SWAG. If you type `http://` and the server redirects to https, the X4 now switches over by itself.

After that, updates come over WiFi. On the Device tab, *Check GitHub → Download and offer to the X4* (or tick *automatically*), and the X4 installs the new firmware on its next wake if its battery is at 30 % or more.

### Buttons and the status corner

The top-right corner of the screen, as you hold it, always tells you the X4's state:

| Corner | Means |
|---|---|
| 🌙 moon | **Asleep.** Press POWER first |
| ◉ eye + "awake" | Awake: the buttons work for 45 s after the last press |
| ••• + a name | Loading what you pressed (e.g. "Reading - updating") |
| ✕ "offline" / "no WiFi" | The last fetch failed |

| Button | Does |
|---|---|
| **Power** (short) | Wake up, or go back to sleep |
| **Power** (hold) | Menu: WiFi setup, refresh all, info, power off |
| **Front 1–4** | Show that button's dashboard (press again to refresh) |
| **Side buttons** | Step one item back or forward (highlight, artwork, session, book) |

Paging is deliberately light. Highlights and artworks change by themselves on the server (`rotate_minutes`, `rotate`). The side buttons only nudge the selection, and once the **button hold** runs out (30 min by default, Schedule tab) the X4 goes back to the schedule and the first page.

## 3. Schedule

Rules on the **Schedule** tab decide what timed refreshes show, for example *weekdays 07:00–09:30 → Today, every day 21:00–23:59 → Reading*. The first rule that matches wins. With none matching, the X4 keeps its last dashboard. The X4 also wakes at the start of each rule, so a switch happens on time even with a long refresh interval. A scheduled dashboard doesn't need to be on a button.

## 4. Dashboard files

```yaml
name: Today
description: shown in the library
orientation: landscape      # optional; default from the Device tab
colors: 4                   # optional: 4 grays or 2 = black/white (faster button presses)
refresh_minutes: 30         # optional override
refresh: full               # optional, for 1-bit dashboards: full | half | fast
grid: [12, 8]               # columns, rows
style: {padding: 16, gap: 12, borders: false}
widgets:
  - type: weather
    area: [0, 1, 8, 7]      # column, row, width, height in cells
    title: Outside          # optional caption
    options: {variant: full}
```

Click a dashed widget area in the preview to jump to its YAML. Every save keeps a backup in `data/backups/`. The top 22 px stay clear for the status corner.

## 5. Art

The **Art** tab holds collections, which are playlists of artworks. Search the Met, the Cleveland Museum of Art or the Art Institute of Chicago (public-domain works) and click *Add*, or upload your own images. Every artwork is shown as the X4 will show it. Click one to change:

- **Crop** (drag on the picture) and **rotate**
- **Dithering:** Floyd–Steinberg (smooth), Atkinson (crisp, brighter), ordered (regular, print-like) or none (flat tones)
- **Tones:** brightness, contrast, gamma, sharpness, automatic contrast stretch, and a **colour filter**. The panel only shows gray, so saturation has no effect. Instead, a red/orange/yellow/green/blue filter chooses which colours come out light or dark, as in black-and-white photography.
- **Fit:** the whole picture, or filling the screen
- **Label:** beside the picture when there's room, otherwise below it. It gives the title, the artist and date, and the museum. You can override any of these.

An `art` widget plays one collection: `options: {collection: favourites, rotate: daily}` (or `hourly`, or a number of minutes).

## 6. Reading data

- **Readwise Books API:** sessions are mirrored and synced every 15 minutes.
  - `reading_session` shows the latest session. The Books API has no field for the in-app AI recap of a session, so the recap is made of the highlights you made during that session, matched by time. A session without highlights falls back to the book's summary.
  - `reading_streak` shades every day with a session; white means you didn't read. It shades by minutes by default; with `metric: words`, words are estimated from each session's start/end position × the book's word count.
- **Readwise highlights** come from the classic export API, mirrored locally, so rotating highlights never hit the rate limits.
- `POST /api/ingest/reading` lets anything add words read for a day (example on the Device tab).

## 7. Writing a widget

Save a `.py` file in `/config/plugins/`; it loads within seconds, and errors show on the Widgets tab. Start from `plugins/_example_plugin.py`.

```python
from inkdash import Widget, register

@register
class Plants(Widget):
    name = "plants"                        # `type: plants`
    title = "Plants to water"
    options = {"entity": {"default": "sensor.plants_due"}}
    ttl = 900                              # fetch() is cached this long, refreshed in the background

    async def fetch(self, ctx):
        url, token = ctx.secret("home_assistant_url"), ctx.secret("home_assistant_token")
        st = await ctx.http.json(f"{url}/api/states/{self.opts['entity']}",
                                 headers={"Authorization": f"Bearer {token}"})
        return st["attributes"].get("plants", [])

    def draw(self, c, data, ctx):          # c: Canvas the size of the widget
        c.icon("flower", (24, 24), size=40)
        c.text_box((56, 0, c.w - 56, c.h), ", ".join(data) or "All good", max_size=28)
```

What a widget can use:

- **Canvas:** `text`, `text_box` (wrap and shrink to fit), `fit_size`, `icon` (any [Material Design Icon](https://pictogrammers.com/library/mdi/), the same names Home Assistant uses), `rect`, `hline`, `gray` (solid panel tones), `image` (dithered photo). `c.gray4` tells you whether the dashboard uses four grays.
- **Context:** `ctx.now`, `ctx.page`, `ctx.location`, `ctx.units`, `ctx.device` (battery, signal), `ctx.secret(name)`, `ctx.http.json/bytes` (cached), `ctx.state(ns)` (a dict saved to disk).
- **Extra packages:** put them in `/config/requirements.txt` and restart once; they're installed into `/config/pylib`.

## Notes

- **Four grays:** frames are sent as three planes (144 KB): the black-and-white image, then the absolute LSB and MSB gray planes. The firmware shows them through the FreeInk SDK's grayscale path, the one CrossPoint uses for images. A gray refresh always runs the full waveform, so a dashboard set to `colors: 2` reacts faster to the buttons.
- **Status corner:** it is redrawn with a windowed update that keeps the grays outside the window. If a panel's driver can't do that, the corner simply isn't drawn rather than wiping the image.
- **Waking up:** only the power button can wake the X4 from deep sleep. The front and side buttons sit on resistor-ladder pins that can't wake the ESP32-C3.
- **Timed wakes on battery:** the firmware keeps the battery latch (GPIO13) held high through deep sleep.
- **Open data:** Open-Meteo is free for non-commercial use. The museum images are public domain (AIC, Met Open Access, CMA Open Access, CC0).
- **Licences:** Inter and Literata are under the SIL OFL, and Material Design Icons under the Pictogrammers Free License. The licence files are in `server/inkdash/fonts/`.
