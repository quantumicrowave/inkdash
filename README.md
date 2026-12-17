<p align="center"><img src="docs/icon.png" width="96" alt=""></p>

# inkdash

Server-rendered dashboards for the **Xteink X4**. A small container on your Unraid box draws every screen in the panel's four grays. Every few hours (3 by default) the X4 turns on WiFi and syncs every dashboard it can show, with all the items its side buttons step through, onto its SD card, together with a plan of what to show until the next sync. In between it wakes without WiFi to move on by itself (the next highlight, today's artwork, a scheduled dashboard) and works from the card when you press buttons. Dashboards, button assignments, data sources, the schedule and device settings are all edited in a web UI, and widgets are Python plugins you drop into a folder. Nothing gets rebuilt or reflashed when you change what's on the screen.

![example dashboards](docs/dashboards.png)

## What's in the box

The web UI is built around one distinction: **templates** belong to data sources, **dashboards** are what you put on the X4.

- **Dashboards:** *Button 1–4*, or a front button on the X4 mockup, shows what that button does; an empty button offers one of your dashboards, a template, or a blank layout. A dashboard made from a template **follows it**: you fill in what it asks for (Home Assistant entities with suggestions from your server, an art collection, text), set its name, refresh and, where something on it reacts to them, its side buttons. It follows the X4's orientation too, with the template's portrait layout when there is one. Change its layout and it becomes **your own**. The **Library** holds what is yours: dashboards you drew or changed, and your own templates. A template dashboard left as it is lives on its button only. Each dashboard is one file, `/config/dashboards/<id>.yaml`.
- **Data sources:** one collapsible card per source (Weather, Readwise, Home Assistant, Art, any your plugins register, and sources you add yourself), each with an on/off switch, its settings and keys, its widgets and its templates. Art's collections and museum search open from the Art card. Plugin files (`.py`) can be uploaded here.
- **Device:** firmware updates, the X4's last report, and the server URL and token it connects with.
- **Settings:** display (orientation, 4 grays or black and white), refreshing, quiet hours, time and language, and the schedule.

The ☰ menu in the corner has *Refetch all data*, the light / dark theme, the server's logs, and an about window with the version and links.

**Switching a source off** puts away everything made from it: its dashboards leave the Dashboards tab and their buttons go blank on the X4, and its widgets leave the editor's reference. Switch it back on and they return where they were.

**Your own sources** are for plugins: give one a name, its keys (read in a plugin with `ctx.secret("name")`), the plugin widgets it provides, and templates. Removing it deletes its keys and templates; dashboards made from them keep their layout as your own.

| Widget | Shows |
|---|---|
| `header` | Day and date, location, X4 battery |
| `weather` | Open-Meteo (no key): now, range, wind, sunset, hourly strip with rain, the next days, **what to wear** and **umbrella yes/maybe/no**; the side buttons step through the week |
| `ha_climate` | One compact line per room: temperature large, humidity small |
| `ha_sensors`, `ha_template` | Any Home Assistant entities, or a Jinja template |
| `readwise_highlight` | One highlight, rotating by itself every N minutes, with **rules** for what to show when (Daily Review in the morning, favourites at night…) |
| `reading_session` | Your last Readwise Books session: mini cover, time, progress, words read and pace, and the passages you highlighted during it (or the book's latest highlight) |
| `readwise_book` | Current book: cover, progress, last session, summary |
| `reading_streak` | Heatmap of the last N weeks (or a month calendar), shaded by minutes, words or XP; streak; books vs. yearly goal |
| `art` | One artwork from a **collection**, tuned per artwork (Data sources → Art) |
| `text`, `divider`, `image_url`, `device_status` | Odds and ends; these and `header` are always available |

## 1. Server on Unraid

Every push to `main` builds `ghcr.io/quantumicrowave/inkdash:latest` (amd64 and arm64) and, when the firmware version changes, publishes a `firmware-v*` release.

1. Copy `deploy/unraid-template-inkdash.xml` to `/boot/config/plugins/dockerMan/templates-user/my-inkdash.xml`, then use *Docker → Add Container → inkdash*.
2. The template joins the `proxynet` network so SWAG can reach it by name; change that if your SWAG uses another network.
3. To update, use Unraid's *Check for updates*.

The container listens on two ports:

- **8080: the web UI and the API.** SWAG reaches it as `inkdash:8080` on the proxy network. Leave it unmapped and the web UI is only reachable through SWAG (and Authelia).
- **8081: the X4 only.** It answers `/api/device/*` (with the device token) and `/healthz`, and a 404 for everything else, so the UI never shows up there. Map it to the LAN and set the X4's server URL to `http://<server LAN IP>:8081`: plain HTTP on the LAN skips the TLS handshake and decryption the X4's chip is slow at, and the reverse proxy, so fetches are quicker and fail less. Set `DEVICE_PORT=0` to turn this port off.

Or build on the server itself: `docker compose -f deploy/docker-compose.yml up -d --build`.

Everything lives in `/mnt/user/appdata/inkdash`:

```
settings.yaml       device, sources, buttons, schedule    (Settings and Data sources tabs)
dashboards/*.yaml   one file per dashboard                (Dashboards tab)
templates/          your own templates                    (Data sources tab)
art/                collections.yaml + your own images    (Data sources → Art)
secrets.yaml        tokens                                (Data sources tab)
plugins/            your widgets, hot-loaded
firmware/           firmware offered to the X4 over WiFi
data/               caches, Readwise mirrors, reading history, backups of every save
```

A v1 `config.yaml` is split into these files on first start.

Open `http://<unraid-ip>:8080`. On **Data sources**, search your city under Weather, paste your Readwise token (one token covers highlights and Readwise Books), and add the Home Assistant URL and token. Set the time zone on **Settings**, and you're done.

### SWAG

Copy `deploy/inkdash.subdomain.conf` to `/mnt/user/appdata/swag/nginx/proxy-confs/`. The X4's endpoints authenticate with the device token, so they keep working if you put the UI behind Authelia/Authentik. Without SSO, set the `INKDASH_UI_PASSWORD` variable on the container.

## 2. The X4

The X4 needs a **microSD card** (any size; it uses a folder named `inkdash`). Every dashboard it can show, with every artwork, highlight, reading session and forecast day its side buttons step through, is kept there, so manual wakes don't need WiFi. Only changed frames are downloaded on each sync, compressed; the first sync of a large highlight pool or art collection can take a minute or two.


Flash once over USB. Take `inkdash-x4-<version>.bin` from the newest [firmware release](https://github.com/quantumicrowave/inkdash/releases), open a web flasher (`https://xteink.dve.al` or `https://crosspointreader.com/#flash-tools`) and choose *Custom .bin*. Or build it yourself: `cd firmware && ./scripts/get_sdk.sh && pio run -t upload`. Back up the stock firmware first if you might want it again: `esptool.py --chip esp32c3 read_flash 0x0 0x1000000 x4-stock.bin`.

On first boot the X4 shows two QR codes: scan the first to join its **inkdash-setup** WiFi, the second to open the setup page. Pick your WiFi there and enter the server URL and device token from the **Device** tab. Best is the LAN device port, `http://<server LAN IP>:8081` (see above). The address you open the web UI at works too (including `https://` behind SWAG), just slower; if you type `http://` and the server redirects to https, the X4 switches over by itself. The menu's *Web UI* QR code always points at where you open the web UI, whichever address the X4 uses.

After that, updates come over WiFi: on the X4, open the menu → *Firmware* (it asks the server to fetch the newest release, then installs it), or on the Device tab use *Check GitHub → Download and offer to the X4* (or tick *automatically*) and the X4 installs it on its next wake with at least 30 % battery. What changed in each version is in the [changelog](CHANGELOG.md).

### Buttons and the status corner

The top-right corner of the screen, as you hold it, shows the X4's state with an icon, never words:

| Corner | Means |
|---|---|
| moon | **Asleep.** Press POWER first |
| eye | Awake: the buttons work, from the SD card, for 45 s after the last press |
| WiFi | Awake and connected (after *Sync now*, for instance) |
| ! | What you pressed for isn't there: a frame not on the card yet, or an empty button |

Working without WiFi is normal, so nothing marks it. When a sync goes wrong, the menu's *Sync now* and the Device tab's wake log say what happened.

On a gray frame the corner is drawn into the picture and the whole screen refreshes, because the X4's panel can't update a small window without losing the grays, so waking up doesn't redraw at once: the buttons work immediately and the corner changes with the first new frame. On a black-and-white dashboard only the corner flashes.

| Button | Does |
|---|---|
| **Power** while asleep | Wake up |
| **Power** while awake | Short press: the device menu. Long press: sleep |
| **Front 1–4** | Show that button's dashboard, straight from the SD card (no WiFi) |
| *(while browsing)* | Button presses show a quick black-and-white frame (dithered, a fast refresh), and after a few seconds without a press the same frame turns 4-gray; the delay is on the Settings tab (0 = always gray) |
| **Side buttons** | Step through the dashboard's items, from the card: whatever its widgets do with them (the next highlight, artwork, session or book, the coming days of the weather), set per dashboard as *previous*, *next*, *random*, *back to the start* or nothing |

Highlights and artworks change by themselves (`rotate_minutes`, `rotate`): the server works out when, and the X4 follows that plan between syncs. What you pick stays for the **button hold** (30 min by default, Settings tab); after that the X4 goes back to the schedule and every dashboard to its current item. It syncs every *Sync every* hours (Settings tab, or the device menu), and also just after midnight so dates and the forecast are the new day's; quiet hours mean no wakes at all. Each sync and timed wake is noted in a short log in the X4's internal flash, shown on the Device tab.

**The device menu** is a list in three sections. One front rocker (and the side buttons) moves up and down, *Select* runs or changes the highlighted item, *Back* or POWER leaves; small labels next to the buttons say which is which. *Sync now* fetches everything that changed (it says when the last sync was); the X4 otherwise syncs on its timed wakes only. *Orientation*, *Colours* and *Sync every* are saved to the server at once. *Firmware* fetches the newest release and, on a second press, installs it. Then *Web UI* (a QR code), *WiFi setup*, *Format SD card* (shows how full it is; press Select twice to erase and reformat the whole card, after which the next sync downloads everything again), *Restart* and *Power off*.

Each dashboard's settings say how many screens it puts on the X4 and how much space they take; templates where that number is a choice (reading sessions, books, highlights, weather days) have a setting for it. Under the preview is the total: frames on the X4, their size on the SD card, and what a sync from scratch downloads.

**Low battery:** below 5 % the X4 shows an empty battery and a reminder, stops fetching, and checks every three hours until it is above 10 %.

## 3. Schedule

Rules on the **Settings** tab decide what timed refreshes show, for example *weekdays 07:00–09:30 → Weather, every day 21:00–23:59 → Reading*. The first rule that matches wins. With none matching, the X4 keeps its last dashboard. The X4 also wakes at the start of each rule, so a switch happens on time even with a long refresh interval. A scheduled dashboard doesn't need to be on a button.

## 4. Dashboard files

```yaml
name: Morning
description: shown in the library
orientation: landscape      # your own dashboards keep theirs; template ones follow the X4
refresh: full               # optional, for 1-bit dashboards: full | half | fast
grid: [12, 8]               # columns, rows
style: {padding: 16, gap: 12, borders: false}
widgets:
  - type: weather
    area: [0, 1, 8, 7]      # column, row, width, height in cells
    title: Outside          # optional caption
    options: {variant: full}
```

A dashboard made from a template is short; the layout comes from the template:

```yaml
template: home
name: Upstairs
variables:
  rooms:
    - {name: Bedroom, temperature: sensor.bedroom_temperature, humidity: sensor.bedroom_humidity}
```

A template (`/config/templates/<id>.yaml`) is a full layout plus `source:` and `variables:` (types `text`, `number`, `select`, `entity`, `entities`, `list`, `collection`), used as `${name}` in widget options. An optional `portrait:` block (its own `grid`, `style` and `widgets`) is used when the X4 is held upright.

`side_buttons: {left: random, right: next}` sets the side buttons (previous, next, random, first, none). Click a dashed widget area in the preview to jump to its YAML. Every save keeps a backup in `data/backups/`. The top 22 px stay clear for the status corner.

## 5. Art

Open **Data sources → Art → Collections and artworks**. The left column lists your collections (playlists of artworks) and, under *Add artworks*, the image sources: Wikimedia Commons, the Cleveland Museum of Art, the Art Institute of Chicago, the Met, or your own images. A source opens on the right with its search box (or the upload) on top and its last search. Clicking a result opens it in the editor, so you can crop and tune it and see it as the X4 will before adding it. The Met's API refuses some servers' addresses; if it does, the other sources still work. Every artwork in a collection is shown as the X4 will show it; click one to change:

- **Crop** (drag on the picture) and **rotate**
- **Dithering:** Floyd–Steinberg (smooth), Atkinson (crisp, brighter), ordered (regular, print-like) or none (flat tones)
- **Tones:** brightness, contrast, gamma, sharpness, automatic contrast stretch, and a **colour filter**. The panel only shows gray, so saturation has no effect. Instead, a red/orange/yellow/green/blue filter chooses which colours come out light or dark, as in black-and-white photography.
- **Fit:** the whole picture, or filling the screen
- **Label:** beside the picture when there's room (using all the height it has), otherwise below it. It gives the title, the artist and date, and the museum or licence. You can override any of these.

An `art` widget plays one collection: `options: {collection: favourites, rotate: daily}` (or `hourly`, or a number of minutes).

## 6. Reading data

- **Readwise Books API:** sessions are mirrored and synced every 15 minutes.
  - `reading_session` shows the latest session. The Books API has no field for the in-app AI recap of a session, so the recap is made of the highlights you made during that session, matched by time. A session without highlights shows the newest highlight from that book (`recap_fallback: latest`; or `summary`, `caption`, `none`). Words read and words per minute come from the session's start/end position and the book's word count.
  - `reading_streak` shades every day with a session; white means you didn't read. It shades by minutes by default (or `metric: words` / `xp`), over `weeks: 18` by default.
- **Readwise highlights** come from the classic export API, mirrored locally, so rotating highlights never hit the rate limits.

## 7. Writing a widget

Upload a `.py` file on **Data sources** (or save it in `/config/plugins/`); it loads within seconds, and errors show there and in the header. Assign its widgets to a source of your own, or let the plugin add a card itself with `register_source(...)`; set `side_buttons = "…"` on a widget that reads `ctx.page`, so the UI knows what the side buttons do. Start from `plugins/_example_plugin.py`.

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

- **Four grays:** frames are sent as three planes (144 KB): the black-and-white image, then the absolute LSB and MSB gray planes. The firmware shows them through the FreeInk SDK's grayscale path, the one CrossPoint uses for images. A gray refresh always runs the full waveform, so black and white (Settings) reacts faster to the buttons.
- **Waking up:** only the power button can wake the X4 from deep sleep. The front and side buttons sit on resistor-ladder pins that can't wake the ESP32-C3.
- **Timed wakes on battery:** the firmware keeps the battery latch (GPIO13) held high through deep sleep.
- **Open data:** Open-Meteo is free for non-commercial use. The museum images are public domain (AIC, Met Open Access, CMA Open Access, CC0). Wikimedia Commons files carry their own licences, which the label shows. Requests identify themselves honestly as inkdash.
- **Licences:** Inter and Literata are under the SIL OFL, and Material Design Icons under the Pictogrammers Free License. The licence files are in `server/inkdash/fonts/`.
