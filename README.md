<p align="center"><img src="docs/icon.png" width="96" alt=""></p>

# inkdash

Server-rendered dashboards for the **Xteink X4**: your Readwise highlights, your reading, the weather and art, the kind of things that change a few times a day. A small container on your Unraid box draws every screen in the panel's four grays. Three times a day (06:00, 12:00 and 18:00 by default) the X4 turns on WiFi and syncs every dashboard it can show onto its SD card, with every item its side buttons step through, frames drawn ahead for the hours to come, and a plan of what to show until the next sync. In between it wakes without WiFi to move on by itself, and works from the card when you press buttons, which keeps the battery going for weeks. Everything is edited in a web UI; nothing gets rebuilt or reflashed when you change what's on the screen.

![example dashboards](docs/dashboards.png)

## What's in the box

The web UI is built around one distinction: **templates** come with inkdash, **dashboards** are what you put on the X4.

- **Dashboards:** *Button 1–4*, or a front button on the X4 mockup, shows what that button does; an empty button offers one of your dashboards, a template, or a blank layout. A dashboard made from a template **follows it**: you fill in what it asks for (an art collection, where highlights come from, how many days of weather) and its name. It follows the X4's orientation too, with the template's portrait layout when there is one. Change its layout and it becomes **your own**: a different arrangement, or something static like the date. The **Library** holds those. A template dashboard left as it is lives on its button (or the timeline) only. Each dashboard is one file, `/config/dashboards/<id>.yaml`.
- **Data sources:** one card each for Weather, Readwise and Art, with its settings and key, its widgets and its templates. Art's collections open from the Art card.
- **Settings:** display (orientation, the gray tones), the sync times, the button hold, and the **day timeline**.
- **Device:** firmware updates, the X4's last report (battery and days left, SD card, next sync) and its wake log, and the server URL and token it connects with.

The ☰ menu in the corner has *Refetch all data*, the light / dark theme, the server's logs (with a download), and an about window.

| Template | Shows | Side buttons |
|---|---|---|
| Weather | For the place and units set on the dashboard: now, today's range, wind, sunset, an hourly strip with rain, the next days, **what to wear** and **umbrella yes/maybe/no** (Open-Meteo, no key). Drawn ahead every two hours, so the strip moves on between syncs | ◀ ▶ the next days (3 by default) |
| Readwise Highlights | One highlight, large, from your **favourites** or **all** of them, optionally only some kinds (books, articles, tweets, podcasts, supplementals) and lengths; images, links, stray words and duplicates are left out | Hide this highlight for good, ▶ the next |
| Readwise Daily Review | Today's **Daily Review**, in Readwise's order | ◀ ▶, and past the last one a *Review complete* screen marks the review done in Readwise |
| Readwise Books | Your last Readwise Books session (time, progress, words read and pace, what you highlighted) over a heatmap of your reading with your streak up to yesterday | ◀ ▶ earlier sessions |
| Art | One artwork from a collection of your own pictures, tuned per artwork, with its label | ◀ ▶ the collection |

While the X4 is awake, small icons by its side buttons say what they do on that screen; asleep, the screen is just the dashboard.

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
settings.yaml       device, buttons, timeline, location    (Settings and Data sources tabs)
dashboards/*.yaml   one file per dashboard                 (Dashboards tab)
art/                collections.yaml, uploads/, examples/  (Data sources → Art)
secrets.yaml        tokens                                 (Data sources tab)
firmware/           firmware offered to the X4 over WiFi
data/               caches, Readwise mirrors, hidden highlights, backups of every save
```


Open `http://<unraid-ip>:8080`. On **Data sources**, paste your Readwise token (one token covers highlights and Readwise Books). Search your town in the Weather dashboard's settings, set the day timeline on **Settings**, and you're done. The time zone is the container's `TZ` variable (the Unraid template sets it; UTC without one).

### SWAG

Copy `deploy/inkdash.subdomain.conf` to `/mnt/user/appdata/swag/nginx/proxy-confs/`. The X4's endpoints authenticate with the device token, so they keep working if you put the UI behind Authelia/Authentik. Without SSO, set the `INKDASH_UI_PASSWORD` variable on the container.

## 2. The X4

The X4 needs a **microSD card** (any size; it uses a folder named `inkdash`). Every dashboard it can show, with every artwork, highlight, reading session and forecast day its side buttons step through, is kept there, so manual wakes don't need WiFi. Only changed frames are downloaded on each sync, compressed; the first sync of a large highlight pool or art collection can take a minute or two.


Flash once over USB. Take `inkdash-x4-<version>.bin` from the newest [firmware release](https://github.com/quantumicrowave/inkdash/releases), open a web flasher (`https://xteink.dve.al` or `https://crosspointreader.com/#flash-tools`) and choose *Custom .bin*. Or build it yourself: `cd firmware && ./scripts/get_sdk.sh && pio run -t upload`. Back up the stock firmware first if you might want it again: `esptool.py --chip esp32c3 read_flash 0x0 0x1000000 x4-stock.bin`.

On first boot the X4 shows two QR codes: scan the first to join its **inkdash-setup** WiFi, the second to open the setup page. Pick your WiFi there and enter the server URL and device token from the **Device** tab. Best is the LAN device port, `http://<server LAN IP>:8081` (see above). The address you open the web UI at works too (including `https://` behind SWAG), just slower; if you type `http://` and the server redirects to https, the X4 switches over by itself. The menu's *Web UI* QR code always points at where you open the web UI, whichever address the X4 uses.

After that, updates come over WiFi: on the X4, open the menu → *Firmware* (it asks the server to fetch the newest release, then installs it), or on the Device tab use *Check GitHub → Download and offer to the X4* (or tick *automatically*) and the X4 installs it at its next sync with at least 30 % battery. What changed in each version is in the [changelog](CHANGELOG.md).

### Buttons and the status corner

The top-right corner of the screen, as you hold it, shows the X4's state with an icon, never words:

| Corner | Means |
|---|---|
| moon | **Asleep.** Press POWER first |
| eye | Awake: the buttons work, from the SD card, for 45 s after the last press |
| WiFi | Awake and connected (after *Sync now*, for instance) |
| ! | What you pressed for isn't there: a frame not on the card yet, or an empty button |

Working without WiFi is normal, so nothing marks it. When a sync goes wrong, the menu's *Sync now* and the Device tab's wake log say what happened.

The corner changes by itself, in that corner only: waking up shows the eye and the side-button icons at once, and going back to sleep the moon, without redrawing the screen. Where the icons sat on gray (a portrait artwork, say), the X4 redraws the screen once as it goes to sleep.

| Button | Does |
|---|---|
| **Power** while asleep | Wake up |
| **Power** while awake | Short press: the device menu. Long press: sleep |
| **Front 1–4** | Show that button's dashboard, straight from the SD card (no WiFi), at its current item |
| **Side buttons** | What the icons next to them say: the next or previous item, hide a highlight for good, or move through the Daily Review |

While you browse, every press shows a quick black-and-white frame (dithered, a fast refresh). The 4 grays come when the X4 goes back to sleep, after 45 s without a press, and on the timed wakes that follow the timeline.

What you pick on the X4 stays for the **button hold** (5 min by default, Settings tab); then the timeline takes over again. A highlight you hide with a side button is skipped at once and dropped from the rotation at the next sync; the Readwise Highlights dashboard's settings in the web UI list it, to bring back. Finishing the Daily Review on the X4 shows *Review complete* and syncs straight away to mark it done in Readwise. Each sync and timed wake is noted in a short log in the X4's internal flash, shown and downloadable on the Device tab.

**The device menu** is a list in three sections. One front rocker (and the side buttons) moves up and down, *Select* runs or changes the highlighted item, *Back* or POWER leaves; small labels next to the buttons say which is which. *Sync now* fetches everything that changed (it says when the last sync was, when the next is, and the sync times). *Orientation* is saved to the server at once. *Firmware* fetches the newest release and, on a second press, installs it. Then *Web UI* (a QR code), *WiFi setup*, *Format SD card* (shows how full it is; press Select twice to erase and reformat the whole card, after which the next sync downloads everything again), *Restart* and *Power off*.

Under the preview, *4 grays* / *Quick black & white* switches between the dashboard as the X4 shows it asleep and on timed wakes, and as it shows it while you browse with the buttons. Each dashboard's settings say how many screens it puts on the X4 (and how many it draws ahead) and how much space they take. Under the preview is the total: frames on the X4, their size on the SD card, and what a sync from scratch downloads.

**Low battery:** below 5 % the X4 shows an empty battery and a reminder, stops fetching, and checks every three hours until it is above 10 %.

## 3. The day timeline and syncs

The **day timeline** (Settings tab) is the one place that decides what the X4 shows by itself. It's a list of blocks, each with a time span and a group of dashboards, each dashboard with its own minutes on screen (15 unless you change it):

```yaml
timeline:
  - {from: "06:30", to: "09:00", dashboards: [review, weather], minutes: {weather: 10}}
  - {from: "09:00", to: "06:30", dashboards: [highlights, art], minutes: {art: 60}, stay: [art]}
```

Inside a block its dashboards take turns: each stays on screen for its minutes, then the next one comes on. Each time a dashboard comes round it shows its next item, the next highlight or artwork, carrying on from day to day, unless it is set to **stays** (`stay:`): then it shows the item you left it at on the X4, and only you move it on. Alone in a block, a dashboard stays on screen and its minutes are how often it moves on to its next item. The Daily Review stays unless you change it, and starts from its first highlight each morning. A dashboard that moves on still keeps what you picked until its next turn. Weather and Readwise Books always show their latest. A block whose `to` equals its `from` lasts all day; where blocks overlap the upper one wins (▲ ▼ reorder them, *Duplicate* copies one); outside every block the screen stays as it is. Under each block a line says what its timers do. A dashboard on the timeline doesn't need a front button, and its name opens it. The bar under the blocks shows the day, the sync times and now.

The X4 **syncs** at the times on the Settings tab (`06:00, 12:00, 18:00` by default): new data, a new forecast, the morning's Daily Review. Between syncs it follows the plan from its card, the weather drawn ahead every two hours and "today" turning into "yesterday" at midnight. *Sync now* in its menu fetches at once. A failed sync is retried after 15 minutes, then 30, 60…, never later than the next sync time. When the battery runs flat it makes one last short connection so the web UI says *battery empty, charge it*.

## 4. Dashboard files

```yaml
name: Morning
description: shown in the library
orientation: landscape      # your own dashboards keep theirs; template ones follow the X4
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
template: highlights
name: Morning review
variables: {source: review}
```

Widgets: `header` (day, date, battery), `text`, `divider`, `weather`, `readwise_highlight`, `reading_session`, `reading_streak`, `art`; the editor's reference lists their options. The side buttons do what the first widget with items does (the table above). Click a dashed widget area in the preview to jump to its YAML. Every save keeps a backup in `data/backups/`. The top 28 px stay clear for the status corner and the side-button icons.

## 5. Art

Open **Data sources → Art → Collections and artworks**. The left column lists your collections (playlists of artworks). A collection opens on the right, with two ways to add pictures: **Upload pictures** from your computer, or paste a **direct link** to a picture and the server downloads it. Either way the picture is kept on your server, in `/config/art/uploads`, and nothing is fetched again. One picture opens in the editor so you can give it its label (title, artist, date, where it is) and tune it; several are added at once, to label afterwards. inkdash comes with a **Public domain classics** collection: ten paintings and prints from the Met's Open Access collection (CC0), in `/config/art/examples`.

Every artwork in a collection is shown as the X4 will show it; click one to change:

- **Crop** (drag on the picture) and **rotate**
- **Dithering:** Floyd–Steinberg (smooth), Atkinson (crisp, brighter), ordered (regular, print-like) or none (flat tones)
- **Tones:** brightness, contrast, gamma, sharpness, automatic contrast stretch, and a **colour filter**. The panel only shows gray, so saturation has no effect. Instead, a red/orange/yellow/green/blue filter chooses which colours come out light or dark, as in black-and-white photography.
- **Fit:** the whole picture, or filling the screen
- **Label:** beside the picture when there's room (using all the height it has), otherwise below it: the title, the artist and date, and where the piece is. For a picture of your own, its file name is the title until you set one.

Taking a picture out of every collection deletes it from `uploads`. An `art` widget plays one collection: `options: {collection: classics}`; the day timeline moves it on.

## 6. Readwise

- **Highlights** come from the export API, mirrored locally and refreshed every half hour, so a rotation never hits the rate limits. Chapter headings (Readwise's `.h1`–`.h6`) are left out. A **Readwise Highlights** dashboard takes your favourites or all of them, optionally only some kinds and lengths (*Shortest*, 6 words by default, and *Longest*). Its quality filter always leaves out highlights that are only an image or a link, hardly any words (numbers, symbols) or a duplicate, and shows the rest as read: images and bare links dropped, links reduced to their words, markdown emphasis gone. Its settings in the web UI show a grid of every highlight that passes, in the order the X4 goes through them: click one to hide it from inkdash for good, or a hidden one to bring it back; *show left out* adds what the filter skips, each with why. A **Readwise Daily Review** dashboard shows today's review as Readwise picked it, unfiltered. Nothing is changed in Readwise, except that finishing the Daily Review on the X4 marks the review done.
- **Readwise Books:** sessions are mirrored and synced every 15 minutes.
  - `reading_session` shows the latest session. The Books API has no field for the in-app AI recap of a session, so the recap is made of the highlights you made during that session, matched by time. A session without highlights shows the newest highlight from that book (`recap_fallback: latest`; or `summary`, `caption`, `none`). Words read are how far the position moved times the book's word count: the edition's in Readwise Books, else the same book's in Readwise Reader, else its pages at 275 words (marked ≈); words per minute divide that by the reading time.
  - `reading_streak` shades every day with a session; white means you didn't read. It shades by minutes by default (or `metric: words` / `xp`), over `weeks: 18` by default. The streak counts up to yesterday, so not having read yet today never breaks it.

## Notes

- **Four grays:** frames are kept as four planes: the black-and-white image, the absolute LSB and MSB gray planes, and a dithered black-and-white version for quick browsing. The firmware shows the grays through the FreeInk SDK's grayscale path, the one CrossPoint uses for images.
- **Waking up:** only the power button can wake the X4 from deep sleep. The front and side buttons sit on resistor-ladder pins that can't wake the ESP32-C3.
- **Timed wakes on battery:** the firmware keeps the battery latch (GPIO13) held high through deep sleep.
- **Open data:** Open-Meteo is free for non-commercial use. The example artworks are from the Met's Open Access collection (CC0); `server/inkdash/example/art/README.md` lists them. Requests identify themselves honestly as inkdash.
- **Licences:** Inter and Literata are under the SIL OFL, and Material Design Icons under the Pictogrammers Free License. The licence files are in `server/inkdash/fonts/`.
