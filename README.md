<p align="center"><img src="docs/icon.png" width="96" alt=""></p>

# inkdash

Server-rendered dashboards for the **Xteink X4**: your Readwise highlights, your reading, the weather and art, the kind of things that change a few times a day. A small container on your Unraid box draws every screen in the panel's four grays. Three times a day (06:00, 12:00 and 18:00 by default) the X4 turns on WiFi and syncs every dashboard it can show onto its SD card, with every item its side buttons step through, frames drawn ahead for the hours to come, and a plan of what to show until the next sync. In between it wakes without WiFi to move on by itself, and works from the card when you press buttons, which keeps the battery going for weeks. Everything is edited in a web UI; nothing gets rebuilt or reflashed when you change what's on the screen.

![example dashboards](docs/dashboards.png)

## What's in the box

The web UI shows the X4 on the left, with the dashboard you're looking at (*Icons* adds the icons the X4 shows by its side buttons while awake), and tabs on the right, in three groups:

- **Dashboards:** every dashboard with its front button and the parts of the day that show it. *New dashboard* opens a gallery of templates, each previewed full size on the X4 picture. A dashboard made from a template **follows it**: you fill in what it asks for (a collection, a highlight list, a place, a photo list), its name, its front button and what its side buttons do, as a pair: Previous · Next, Previous · Random, Random · Next, Random · Random, Discard · Next or Discard · Random (highlights), or Nothing. Change its layout in the YAML and it becomes **your own**. Each dashboard is one file, `/config/dashboards/<id>.yaml`.
- **Rotations:** the day and the rotations it plays (section 3).
- **Art:** one pool of artworks and the collections that play them (section 5).
- **Highlights:** your highlight lists and what each lets through (section 6).
- **Photos:** photo lists of Immich albums and the photos each plays (section 6).
- **Device:** what the next sync changes, the sync times, the display, firmware updates, the X4's last report and its wake log.
- **Connections:** the Readwise token, the Immich address and key, and the server URL and device token the X4 connects with.

The ☰ menu in the corner has the light / dark theme, 12 or 24-hour time, *Refetch all data*, *Back up* and *Restore a backup…* (settings, dashboards, lists, art with your pictures and hidden highlights, as one zip; not your keys), the server's logs (with a download), and an about window. Deleting something shows *Undo* for a few seconds instead of asking first.

| Template | Shows | Side buttons |
|---|---|---|
| Day at a glance | The date, today's weather, a highlight and your reading streak on one screen | none |
| Weather | For the place and units set on the dashboard: now, today's range, wind, sunset, an hourly strip with rain, the next days, **what to wear** and **umbrella yes/maybe/no** (Open-Meteo, no key). Drawn ahead every two hours, so the strip moves on between syncs | ◀ ▶ the next days (3 by default) |
| Sky | Sunrise and sunset, the day's length and how it changes, golden hour, the moon's phase and the next full or new moon, and the next solstice or equinox; worked out on the server, no network | none |
| Air and pollen | The European air quality index with PM2.5, PM10 and ozone, and today's pollen levels (Open-Meteo, no key; pollen is Europe only) | none |
| Readwise Highlights | One highlight, large, from a highlight list; images, links, stray words and duplicates are left out | Hide this highlight for good, ▶ the next |
| Readwise Daily Review | Today's **Daily Review**, in Readwise's order | ◀ ▶, and past the last one a *Review complete* screen marks the review done in Readwise |
| Readwise Books | Your last Readwise Books session (time, progress, words read and pace, what you highlighted) over a heatmap of your reading with your streak up to yesterday | ◀ ▶ earlier sessions |
| Art | One artwork from a collection, tuned per artwork, with its label | ◀ ▶ the collection |
| Immich photos | Photos from a photo list of Immich albums, with their date and place | ◀ ▶ the photos |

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
settings.yaml        device, buttons, rotations, the day     (Device tab)
dashboards/*.yaml    one file per dashboard                  (Dashboards tab)
art/                 library.yaml, uploads/, examples/       (Art tab)
highlight-lists.yaml the highlight lists                     (Highlights tab)
photo-lists.yaml     the photo lists                         (Photos tab)
secrets.yaml         tokens and keys                         (Connections tab)
firmware/            firmware offered to the X4 over WiFi
data/                caches, Readwise mirrors, hidden highlights, backups of every save
```


Open `http://<unraid-ip>:8080`. On **Connections**, paste your Readwise token (one token covers highlights and Readwise Books). Search your town in the Weather dashboard's settings, plan the day on the **Device** tab, and you're done. The time zone is the container's `TZ` variable (the Unraid template sets it; UTC without one).

### SWAG

Copy `deploy/inkdash.subdomain.conf` to `/mnt/user/appdata/swag/nginx/proxy-confs/`. The X4's endpoints authenticate with the device token, so they keep working if you put the UI behind Authelia/Authentik. Without SSO, set the `INKDASH_UI_PASSWORD` variable on the container.

## 2. The X4

The X4 needs a **microSD card** (any size; it uses a folder named `inkdash`). Every dashboard it can show, with every artwork, highlight, reading session and forecast day its side buttons step through, is kept there, so manual wakes don't need WiFi. Only changed frames are downloaded on each sync, compressed; the first sync of a large highlight pool or art collection can take a minute or two.


Flash once over USB. Take `inkdash-x4-<version>.bin` from the newest [firmware release](https://github.com/quantumicrowave/inkdash/releases), open a web flasher (`https://xteink.dve.al` or `https://crosspointreader.com/#flash-tools`) and choose *Custom .bin*. Or build it yourself: `cd firmware && ./scripts/get_sdk.sh && pio run -t upload`. Back up the stock firmware first if you might want it again: `esptool.py --chip esp32c3 read_flash 0x0 0x1000000 x4-stock.bin`.

On first boot the X4 shows two QR codes: scan the first to join its **inkdash-setup** WiFi, the second to open the setup page. Pick your WiFi there and enter the server URL and device token from the **Connections** tab. Best is the LAN device port, `http://<server LAN IP>:8081` (see above). The address you open the web UI at works too (including `https://` behind SWAG), just slower; if you type `http://` and the server redirects to https, the X4 switches over by itself.

After that, updates come over WiFi: on the X4, open the menu → *Firmware* (it asks the server to fetch the newest release, then installs it), or on the Device tab use *Check GitHub → Download and offer to the X4* (or tick *automatically*) and the X4 installs it at its next sync with at least 30 % battery. What changed in each version is in the [changelog](CHANGELOG.md).

### Buttons and the status corner

The top-right corner of the screen, as you hold it, shows the X4's state with an icon, never words:

| Corner | Means |
|---|---|
| moon | **Asleep.** Press POWER first |
| eye | Awake: the buttons work, from the SD card, for 45 s after the last press |
| WiFi | Awake and connected (after *Sync now*, for instance) |
| ! | What you pressed for isn't there: a frame not on the card yet, or an empty button |

Working without WiFi is normal, so nothing marks it. After each sync the server checks the X4's log against the wakes its plan asked for; missed wakes or restarts on its own show in *Last report → Wakes* and in the header. When a sync goes wrong, the menu's *Sync now* and the Device tab's wake log say what happened.

The corner changes by itself, in that corner only: waking up shows the eye and the side-button icons at once, and going back to sleep the moon, without redrawing the screen. Where the icons sat on gray (a portrait artwork, say), the X4 redraws the screen once as it goes to sleep.

| Button | Does |
|---|---|
| **Power** while asleep | Wake up |
| **Power** while awake | Short press: the device menu. Long press: sleep |
| **Front 1–4** | Show that button's dashboard, straight from the SD card (no WiFi), at its current item |
| **Side buttons** | What the icons next to them say: the next or previous item, hide a highlight for good, or move through the Daily Review |

While you browse, every press shows a quick black-and-white frame (dithered, a fast refresh). The 4 grays come when the X4 goes back to sleep, after 45 s without a press, and on the timed wakes that follow the day.

What you pick on the X4 stays for the **button hold** (5 min by default, Device tab); then the day's plan takes over again. A highlight you hide with a side button is skipped at once and dropped from the rotation at the next sync; the Highlights tab lists it, to bring back. Finishing the Daily Review on the X4 shows *Review complete* and syncs straight away to mark it done in Readwise. Each sync and timed wake is noted in a short log in the X4's internal flash, shown and downloadable on the Device tab.

**The device menu** is a list in two sections. One front rocker (and the side buttons) moves up and down, *Select* runs or changes the highlighted item, *Back* or POWER leaves; small labels next to the buttons say which is which. *Sync now* fetches everything that changed (it says when the last sync was, when the next is, and the sync times). *Today* lists the parts of the day still to come and what each plays. *Firmware* fetches the newest release and, on a second press, installs it. Then *WiFi setup*, *Format SD card* (shows what inkdash's frames take; press Select twice to erase and reformat the whole card, after which the next sync downloads everything again), *Restart* and *Power off*.

Under the preview, *4 grays* / *Quick black & white* switches between the dashboard as the X4 shows it asleep and on timed wakes, and as it shows it while you browse with the buttons. Each dashboard's settings say how many screens it puts on the X4 (and how many it draws ahead) and how much space they take. Under the preview is the total: frames on the X4, their size on the SD card, and what a sync from scratch downloads.

**Low battery:** below 5 % the X4 shows an empty battery and a reminder, stops fetching, and checks every three hours until it is above 10 %.

## 3. The day and syncs

The Rotations tab decides what the X4 shows by itself, with two things:

- **Rotations:** groups of dashboards taking turns, each dashboard with its own minutes on screen (15 unless you change it). A dashboard alone in a rotation never leaves the screen: its minutes are how often it moves on to its next item (*next every … min*), and a dashboard that stays or always shows its latest (weather) has no timer at all. Each time a dashboard comes round it shows its next item, the next highlight or artwork, carrying on from day to day, unless it is set to **stays**: then it shows the item you left it at on the X4, and only you move it on. Alone in a rotation, a dashboard stays on screen and its minutes are how often it moves on. The Daily Review stays unless you change it, and starts from its first highlight each morning. Weather and Readwise Books always show their latest.
- **The day:** a bar from midnight to midnight, split into parts; each part plays one rotation, or nothing (the screen stays as it is). Drag a division to move it, click a part to choose its rotation (the preview then shows what the X4 shows at that moment), *Split* it or *Remove* it (the part before takes its time). Parts never overlap, and one rotation can play in several parts; a rotation that carries on picks up in the afternoon where the morning left off.

```yaml
rotations:
  morning: {name: Morning, dashboards: [review, weather], minutes: {weather: 10}}
  rest: {name: The rest, dashboards: [highlights, art], minutes: {art: 60}, stay: [art]}
day:
  - {at: "06:30", rotation: morning}
  - {at: "09:00", rotation: rest}
  - {at: "23:00", rotation: null}
```

The Rotations and Device tabs save as you change them. **At the next sync** (Device tab) says what the X4 will download and delete, which dashboards come or go, which settings change, whether it installs firmware, and what it will show until the sync after.

The X4 **syncs** at the times on the Device tab (`06:00, 12:00, 18:00` by default): new data, a new forecast, the morning's Daily Review. Between syncs it follows the plan from its card, the weather drawn ahead every two hours and "today" turning into "yesterday" at midnight. *Sync now* in its menu fetches at once. A failed sync is retried after 15 minutes, then 30, 60…, never later than the next sync time. When the battery runs flat it makes one last short connection so the web UI says *battery empty, charge it*.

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
name: Favourites
variables: {list: favourites}
```

Widgets: `header` (day, date, battery), `text`, `divider`, `weather`, `readwise_highlight`, `reading_session`, `reading_streak`, `art`, `sky`, `air`, `immich`; the editor's reference lists their options. The side buttons do what the first widget with items does (the table above). Click a dashed widget area in the preview to jump to its YAML. Every save keeps a backup in `data/backups/`. The top 28 px stay clear for the status corner and the side-button icons.

## 5. Art

The **Art** tab holds one pool of artworks, kept on your server in `/config/art`, and collections that point into it; one artwork can be in several collections. Add pictures with **Upload pictures**, by pasting a **direct link** (the server downloads it once), or with **Import a CSV**: one row per artwork, with columns for the title (`title`, `name` or `file name`), `artist`, `year`, `location` and the picture's link (`image`, `url` or `link`); Obsidian's `[[links]]` and `![](…)` images are read as their text and address, other columns are ignored, and rows already in your art (same title and artist) are skipped. inkdash comes with ten paintings and prints from the Met's Open Access collection (CC0), in a **Default** collection. Click an artwork to open it, shown as the X4 will show it; ‹ › save it and move to the previous or next one (the arrow keys too):

- **Label:** title, artist, year and where it is, beside the picture when there's room, otherwise below it.
- **Crop** (press *Crop*, drag the corners, *Done*), *Fit the X4* for the screen's shape, *Clear crop*, and **rotate**.
- **Dithering:** Floyd–Steinberg (smooth), Atkinson (crisp, brighter), ordered (print-like) or none (flat tones).
- **Tones:** brightness, contrast, gamma, sharpness, automatic contrast stretch and a **colour filter** (which colours come out light or dark, as in black-and-white photography); *Reset* puts them back.
- **Fit:** the whole picture, or filling the screen. **Collections:** tick the ones it belongs in. *Delete* takes it out of the pool and every collection.

Collections can be renamed, reordered by dragging, and filled in bulk with *Select*. An Art dashboard plays one collection, or all of them.

## 6. Readwise and Immich

- **Highlights** come from the export API, mirrored locally and refreshed every half hour, so a rotation never hits the rate limits. Chapter headings (Readwise's `.h1`–`.h6`) are left out. The **Highlights** tab holds **highlight lists**, each a set of rules: favourites or all highlights, kinds (books, articles, tweets, podcasts, supplementals), *Shortest* and *Longest* in words, only or never some books, only some authors, only some Readwise tags. A **Readwise Highlights** dashboard plays one list. A quality filter always leaves out highlights that are only an image or a link, hardly any words or a duplicate, and shows the rest as read: images and bare links dropped, links reduced to their words, markdown emphasis gone. Under each list, *Shown* holds every highlight it lets through, in the order the X4 goes through them: click one to hide it from inkdash for good. *Hidden* holds those (click one to bring it back), and *Filtered* what the rules and the quality filter skip, each with why. A **Readwise Daily Review** dashboard shows today's review as Readwise picked it, unfiltered. Nothing is changed in Readwise, except that finishing the Daily Review on the X4 marks the review done.
- **Readwise Books:** sessions are mirrored and synced every 15 minutes.
  - `reading_session` shows the latest session. The Books API has no field for the in-app AI recap of a session, so the recap is made of the highlights you made during that session, matched by time. A session without highlights shows the newest highlight from that book (`recap_fallback: latest`; or `summary`, `caption`, `none`). Words read are how far the position moved times the book's word count: the edition's in Readwise Books, else the same book's in Readwise Reader, else its pages at 275 words (marked ≈); words per minute divide that by the reading time.
  - `reading_streak` shades every day with a session; white means you didn't read. It shades by minutes by default (or `metric: words` / `xp`), over `weeks: 18` by default. The streak counts up to yesterday, so not having read yet today never breaks it.
- **Immich:** on the Connections tab, enter your Immich address as the server reaches it (from another container on the same Docker network, Immich's container name, `http://immich_server:2283` in its own compose file; otherwise the LAN address and port) and an API key made under Account settings → API keys with only `album.read`, `asset.read` and `asset.view`. *Save and check* says whether it works, and why not. On the Photos tab a **photo list** plays one or more albums (shared ones too, picked in a window with their covers), shuffled or by date, or *On this day*: photos taken today in earlier years, from the whole library. Its settings for every photo (fit, label, dithering, colour filter) also apply to photos added to the albums later. The grid shows every photo as the X4 will; a click opens it in the same editor as art, to crop, rotate, retitle, tune or hide it. An **Immich photos** dashboard plays a list. Every photo in a list is downloaded to the server, at preview size, into `/config/data/immich` (new ones within minutes), and dithered like art; inkdash never changes anything in Immich.

## Notes

- **Four grays:** frames are kept as four planes: the black-and-white image, the absolute LSB and MSB gray planes, and a dithered black-and-white version for quick browsing. The firmware shows the grays through the FreeInk SDK's grayscale path, the one CrossPoint uses for images.
- **Waking up:** only the power button can wake the X4 from deep sleep. The front and side buttons sit on resistor-ladder pins that can't wake the ESP32-C3.
- **Timed wakes on battery:** the firmware keeps the battery latch (GPIO13) held high through deep sleep.
- **Open data:** Open-Meteo is free for non-commercial use. The example artworks are from the Met's Open Access collection (CC0); `server/inkdash/example/art/README.md` lists them. Requests identify themselves honestly as inkdash.
- **Licences:** Inter and Literata are under the SIL OFL, and Material Design Icons under the Pictogrammers Free License. The licence files are in `server/inkdash/fonts/`.

## Checking changes

`python server/tests/test_core.py` checks the server (timeline maths, the manifest, art, highlight and photo lists, backups) against canned Readwise, Open-Meteo and Immich answers; `python server/tests/render_samples.py` draws every dashboard into `server/samples`; `python server/tests/ui_test.py` (with Playwright and Chromium) checks the web UI in a browser at desktop and phone widths.
