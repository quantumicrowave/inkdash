# inkdash

Server-rendered dashboards for the **Xteink X4**. A small container on your Unraid box draws every screen; the X4 wakes up, downloads one finished 800×480 frame in the panel's four grays, shows it and goes back to deep sleep. Layouts are edited in a web UI with a live preview, and widgets are Python plugins you drop into a folder, so nothing gets rebuilt or reflashed when you change what's on the screen.

```
 ┌──────────── Unraid ────────────┐            ┌──────── Xteink X4 ────────┐
 │  inkdash container             │ 144 KB     │  inkdash firmware          │
 │  ├ web UI (layout + preview)   │  frame     │  ├ WiFi setup portal       │
 │  ├ widgets ← /config/plugins   │ ─────────▶ │  ├ 4 dashboards on buttons │
 │  ├ Readwise / HA / weather /   │  ETag,     │  ├ pages on side buttons   │
 │  │  museum APIs, cached        │  sleep     │  ├ frame cache in flash    │
 │  └ /api/device/frame           │  hints     │  └ deep sleep + OTA        │
 └────────────────────────────────┘            └────────────────────────────┘
```

## What's in the box

| Widget | Shows |
|---|---|
| `header` | Day and date, location, X4 battery, time of the frame |
| `weather` | Open-Meteo (no key): now, range, hourly strip, **what to wear** and **umbrella yes/maybe/no** for the rest of the day |
| `ha_sensors` | Any Home Assistant entities as tiles or a list (temperature, humidity, CO₂, doors, presence…) |
| `ha_calendar` | Agenda from HA calendar entities |
| `ha_template` | Any HA Jinja template, as text |
| `readwise_highlight` | Daily Review, random, favourites, recent, by book or tag; side buttons step through them |
| `readwise_book` | Last book read (Readwise Books API): cover, progress, last session and the book's summary as a recap. Falls back to Reader, then Readwise highlights |
| `reading_streak` | A year of Readwise Books sessions as a GitHub-style calendar, shaded by words read per day, with your streak and books-vs-goal for the year |
| `art` | Daily artwork from your own collection (AIC / Met ids, or your images), or a museum search; dithered |
| `text`, `divider`, `image_url`, `device_status` | Odds and ends |

The **Art finder** tab searches the Art Institute of Chicago and the Met for public-domain works and builds the `items:` list for you.

## 1. Run the server on Unraid

Pick one:

**A. Build on the server (no registry).** With the *Compose Manager* plugin, or from the Unraid terminal:

```sh
cd /mnt/user/appdata && git clone <this repo> inkdash-src   # or copy the folder there
cd inkdash-src && docker compose -f deploy/docker-compose.yml up -d --build
```

Edit `deploy/docker-compose.yml` first: the timezone, and the network name SWAG uses (`proxynet` in the file).

**B. Use the GitHub-built image.** Every push to `main` runs `.github/workflows/build.yml`, which publishes `ghcr.io/quantumicrowave/inkdash:latest` (amd64 + arm64) and a `firmware.bin` artifact. Copy `deploy/unraid-template-inkdash.xml` to `/boot/config/plugins/dockerMan/templates-user/my-inkdash.xml`, then *Docker → Add Container → inkdash*. The package is private by default: make it public on GitHub (Packages → inkdash → Package settings → Change visibility), or log Unraid in to ghcr.io with a personal access token that has `read:packages`.

Either way, the config lives in `/mnt/user/appdata/inkdash`:

```
config.yaml       layout + settings (the web UI edits this; hand edits are picked up too)
secrets.yaml      tokens (Secrets tab)
plugins/          your widgets, hot-loaded
art/              your own images for the art widget
requirements.txt  optional: extra pip packages for your plugins (installed into pylib/ on start)
firmware/         firmware.bin offered to the X4 over WiFi
data/             caches, Readwise mirror, reading history, config backups
```

Open `http://<unraid-ip>:8080`, put your Readwise token and Home Assistant URL + long-lived token on the **Secrets** tab, then edit the layout on the **Layout** tab. The preview re-renders as you type; **Save** (Ctrl/⌘+S) makes it live.

### SWAG

Copy `deploy/inkdash.subdomain.conf` to `/mnt/user/appdata/swag/nginx/proxy-confs/` and restart SWAG. Uncomment the Authelia/Authentik lines if you use SSO: the device and ingest endpoints have their own `location` block, authenticated by the device token, so the X4 keeps working behind SSO. Without SSO, set `INKDASH_UI_PASSWORD` to put a password on the UI.

Point the X4 at the **LAN address** (`http://192.168.x.x:8080`) rather than the SWAG URL if you can. A plain HTTP request on the LAN finishes sooner than a TLS handshake through the proxy, and the time the radio is on is most of the battery cost. HTTPS works if you need it (the firmware encrypts but does not pin the certificate).

## 2. Flash the X4 (once)

You need PlatformIO (`pip install platformio`) and a USB-C data cable.

```sh
cd firmware
./scripts/get_sdk.sh          # FreeInk SDK at the tested commit: X4 display drivers, buttons, battery
pio run -t upload             # build + flash over USB
```

Or skip the toolchain: upload the prebuilt `firmware/inkdash-x4-1.1.0.bin` (or the GitHub Action's `firmware.bin`) as a *Custom .bin* in a web flasher (`https://xteink.dve.al` or `https://crosspointreader.com/#flash-tools`). It uses CrossPoint's partition table, so the app goes to `0x10000` like other X4 firmwares, and you can go back to stock or CrossPoint the same way. Back up the stock firmware first if you might want it: `esptool.py --chip esp32c3 read_flash 0x0 0x1000000 x4-stock.bin`.

On first boot the X4 shows a setup screen and opens a WiFi network named **inkdash-setup**. Join it from your phone, pick your WiFi, and enter the **server URL** and **device token** shown on the web UI's **Device** tab.

Later firmware updates go over WiFi: upload a new `firmware.bin` on the Device tab and the X4 installs it on its next wake (battery ≥ 30 %, one attempt per version).

## 3. Using it

Dashboards are landscape (800×480) by default, held with the front buttons on the **right**. Set `device.orientation: landscape_flipped` to have them on the left, or `portrait` (buttons at the bottom). The X4 picks the setting up from the server, and its own menus and button order follow it. Individual dashboards can still set their own `orientation:`.

| Button | Does |
|---|---|
| **Power** (short) | Wake up. Press again to go back to sleep |
| **Power** (hold) | Device menu: WiFi setup, refresh all, info, power off |
| **Front 1–4** (top to bottom) | Show dashboard 1–4. The cached frame appears instantly, then a fresh one follows. Press the current one again to refresh |
| **Side buttons** (top edge) | Left one: previous page, right one: next page (next highlight, next book, next artwork…) |

From deep sleep only the **power button** can wake the X4. The front and side buttons share two resistor-ladder ADC pins that can't trigger a wake on the ESP32-C3. So it's *power, then navigate*. The device stays awake for 45 s after the last press.

On its own, it wakes on the clock (every `refresh_minutes`, lined up to :00/:30), sends battery and signal readings, and redraws only if the frame changed (ETag). `quiet_hours` stops timed wakes at night.

### Presence sensor

You guessed right: waking the WiFi to ask Home Assistant costs more than the refresh it might save. A connect-and-fetch keeps the radio on for a few seconds at roughly 80–100 mA, while an e-paper refresh is a second or two at a fraction of that. So the check happens on the server, during the wake that is happening anyway. With `device.presence.entity` set, when the room is empty the server tells the X4 to skip the redraw and sleep `away_refresh_minutes` instead. That saves **wakes**, which is where the battery goes. Your button presses always refresh.

## 4. Layout reference

```yaml
dashboards:
  - name: Today
    orientation: landscape         # optional; defaults to device.orientation. landscape (800x480) | portrait (480x800) | *_flipped
    button: 1                      # optional; otherwise the first four dashboards in order
    refresh_minutes: 30            # optional override of device.refresh_minutes
    refresh: full                  # optional: full | half | fast for 1-bit dashboards (full = no ghosting)
    colors: 4                      # optional: 4 grays (default, device.colors) or 2 = black/white
    grid: [4, 12]                  # columns, rows
    style: {padding: 16, gap: 10, borders: false, dividers: false}
    widgets:
      - type: weather
        area: [0, 1, 4, 5]         # column, row, width, height in cells
        title: Outside             # optional caption above the widget
        border: true               # optional frame
        options: {variant: full}   # widget options; the Widgets tab lists all of them
```

Click a widget's dashed outline in the preview to jump to its YAML. Every save keeps a backup in `data/backups/`.

## 5. Writing a widget

Save a file in `/config/plugins/`; it loads within seconds, no restart. Errors show on the Widgets tab instead of crashing anything. `plugins/_example_plugin.py` is a template (files starting with `_` are ignored).

```python
from inkdash import Widget, register

@register
class Plants(Widget):
    name = "plants"                       # used as `type: plants`
    title = "Plants to water"
    options = {"entity": {"default": "sensor.plants_due", "help": "HA sensor with a list"}}
    ttl = 900                             # fetch() result is cached this long, refreshed in the background

    async def fetch(self, ctx):
        url = ctx.secret("home_assistant_url")
        token = ctx.secret("home_assistant_token")
        st = await ctx.http.json(f"{url}/api/states/{self.opts['entity']}",
                                 headers={"Authorization": f"Bearer {token}"})
        return st["attributes"].get("plants", [])

    def page_count(self, data):           # optional: side buttons page through
        return None

    def draw(self, c, data, ctx):         # c: Canvas of this widget's box
        c.icon("flower", (24, 24), size=40)
        c.text_box((56, 0, c.w - 56, c.h), ", ".join(data) or "All good", max_size=28)
```

Things a widget can use:

- **`c` (Canvas):** draws in 8-bit gray, snapped to the panel's tones (`c.gray4` tells you whether this dashboard has four grays or two). `text`, `text_box` (wrap and shrink to fit), `fit_size`, `icon` (any of the ~7,400 [Material Design Icons](https://pictogrammers.com/library/mdi/), the same names Home Assistant uses), `rect`, `hline`, `gray` (dithered fill), `image` (dithered photo), `measure`.
- **`ctx`:** `now` (in your timezone), `page`, `location`, `units`, `device` (battery and signal), `secret(name)`, `http.json` / `http.bytes` (cached), and `state(ns)` (a dict saved to disk with `.save()`).
- **Extra Python packages:** add them to `/config/requirements.txt` and restart the container once.
- **Fonts:** Inter (`family="sans"`) and Literata (`family="serif"`). Drop `/config/fonts/sans-bold.ttf` and friends to override them.

## 6. Reading data: what comes from where

- **Readwise Books API** (`readwise.io/books/api/v1`, same Readwise access token, or set `readwise_books_token` if it needs its own):
  - **Last book:** the book of your most recent reading session, then the books before it (side buttons). Shows its progress, word count, when you last read and for how long, and the catalog `summary` as the recap. Set `recap: review` to show your own review instead, when you wrote one.
  - **Streak calendar:** a year of history from day one. Sessions are mirrored to `data/state/books.json` and synced incrementally every 15 minutes. **Words per day** are estimated from each session's start and end position times the book's word count: percent for ebooks, pages ÷ page count for paper, and seconds ÷ length for audiobooks when you set a length. Minutes, XP and session counts come straight from `stats/sessions-by-day`, and the "17/24 books" comes from `stats/summary`. `metric: minutes` (or `xp`, `sessions`) shades by those instead. The streak itself counts any day with a session.
- **Highlights** come from the classic Readwise export API, mirrored locally and updated every 30 min, so random and favourites never hit its rate limits.
- **Fallbacks:** without Books data, `readwise_book` uses Readwise Reader (summary and progress), then plain Readwise books (latest highlights as the recap). The calendar can also add words from Reader progress (`reader: true`) and anything POSTed to `/api/ingest/reading`.

## Notes and limits

- **Not yet tested on a physical X4.** The firmware compiles against the FreeInk SDK, which CrossPoint uses for the X4 (SSD1677 and the newer UC8179 panel are detected at boot). The pinout, button ladder, portrait rotation and battery latch all come from that code. The server side was run end to end against canned and live API data. If a first flash misbehaves, `pio device monitor` shows the serial log.
- **Timed wakes on battery:** the firmware keeps the X4's battery latch (GPIO13) held high through deep sleep, so the RTC timer can wake it. CrossPoint drops that latch on sleep (a real power-off), which is why stock "sleep" can't wake itself.
- **Four grays.** Frames use all four of the panel's tones (black, dark gray, light gray, white), sent as three planes in 144 KB: the black-and-white image plus the two gray planes. The firmware shows them with the FreeInk SDK's absolute-grayscale mode, the same path CrossPoint uses for sleep covers and images. Text is anti-aliased onto those tones, photos are dithered across them, and the reading calendar uses real grays. A gray refresh always runs the full waveform, so button presses on gray dashboards are slower and flash more than 1-bit ones. Set `colors: 2` on a dashboard (or `device.colors: 2`) for black and white. If your panel's grays look uneven, set `device.gray_levels: [0, 89, 204, 255]` (the X4 Pro's measured values, for example) so dithering targets the tones the panel actually shows.
- **Weather data** comes from Open-Meteo, which is free for non-commercial use.
- **Fonts and icons:** Inter and Literata (SIL OFL) and Material Design Icons (Pictogrammers Free License); licences are in `server/inkdash/fonts/`.
