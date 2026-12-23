<p align="center"><img src="docs/icon.png" width="96" alt=""></p>

# inkdash

Dashboards for the **Xteink X4** e-reader: your Readwise highlights and reading, the weather, art, and photos from Immich, on a 4-gray e-paper screen.

A small server you host draws every screen. A few times a day the X4 connects to WiFi, copies the screens that changed to its SD card along with a plan of what to show when, and goes back to sleep. Between those syncs it follows the plan, and its buttons work, without WiFi. You set everything up in a web page; the X4 only needs flashing once.

> [!WARNING]
> **inkdash is vibe coded.** The server, the firmware, the web page and this README were written by an AI (Claude), directed and tried out by one person on one X4. There are automated tests, but expect bugs and read the code before you trust it with anything that matters. It replaces the X4's firmware, so back up the original first. It comes with no warranty: you use it at your own risk.

![Six dashboards: day at a glance, weather, a highlight, reading, art and sky](docs/dashboards.png)

*Drawn by inkdash with example data.*

## What it shows

| Dashboard | Shows | Side buttons |
|---|---|---|
| Day at a glance | The date, today's weather, a highlight and your reading streak | – |
| Weather | Now, today, the coming hours and days, what to wear, whether to take an umbrella | Other days |
| Sky | Sunrise, sunset, daylight, golden hour, the moon, the next solstice or equinox | – |
| Air and pollen | Air quality; pollen in Europe | – |
| Readwise Highlights | One highlight at a time, from a list you define | Hide it for good · next |
| Readwise Daily Review | Today's review; finishing it marks it done in Readwise | Previous · next |
| Readwise Books | Your last reading session, your streak and a heatmap | Other sessions |
| Art | One artwork at a time from a collection, with its label | Previous · next |
| Photo albums | Photos from Immich albums, with place and date | Previous · next |
| On this day | Photos taken today in earlier years, from your Immich library | Previous · next |

You can also lay out your own from the same building blocks ([Your own layouts](#your-own-layouts)).

## What you need

- An **Xteink X4** with a **microSD card**. inkdash uses a folder named `inkdash` on it.
- Something that runs **Docker** all the time. The instructions are for Unraid; any Docker host works.
- For the matching dashboards, a **Readwise** token or an **Immich** server. Weather, sky, air and art need no account.

## Install

### 1. The server

**Unraid:** copy [`deploy/unraid-template-inkdash.xml`](deploy/unraid-template-inkdash.xml) to `/boot/config/plugins/dockerMan/templates-user/my-inkdash.xml`, then *Docker → Add Container → inkdash*. Set the network to the one your reverse proxy uses, or fill in *Web UI port* to open the page on your LAN.

**Anywhere else:**

```sh
docker run -d --name inkdash --restart unless-stopped \
  -p 8080:8080 -p 8081:8081 -e TZ=Europe/Madrid \
  -v /path/to/inkdash:/config ghcr.io/quantumicrowave/inkdash:latest
```

or use [`deploy/docker-compose.yml`](deploy/docker-compose.yml). The image is built for amd64 and arm64. `latest` is the newest version; every version also has its own tag, to go back to.

| Port | For |
|---|---|
| 8080 | The web page and the API. **It has no password by default:** put it behind a proxy with a login, set `INKDASH_UI_PASSWORD`, or keep it on a network you trust. |
| 8081 | Only what the X4 uses, protected by its device token. Open this one to your LAN. |

Then open `http://<server>:8080`:

1. **Connections:** paste your Readwise token; enter your Immich address and an API key with only `album.read`, `asset.read` and `asset.view`. *Save and check* says whether they work.
2. **Dashboards → Weather:** search for your town.

<details><summary>Environment variables</summary>

| Variable | Default | |
|---|---|---|
| `TZ` | UTC | Your time zone. Set it, or the day's times will be off |
| `PUID`, `PGID` | root | The user that owns `/config` |
| `INKDASH_UI_PASSWORD` | – | A password for the web page (any user name) |
| `READWISE_TOKEN` | – | Instead of entering it under Connections |
| `INKDASH_DEVICE_TOKEN` | generated | The token the X4 uses |
| `DEVICE_PORT` | 8081 | 0 turns the X4's own port off |
| `LOG_LEVEL` | INFO | |

</details>

<details><summary>Behind SWAG</summary>

Copy [`deploy/inkdash.subdomain.conf`](deploy/inkdash.subdomain.conf) to SWAG's `nginx/proxy-confs/` and uncomment the Authelia or Authentik lines if you use one. The X4's own addresses stay reachable, since they check the device token.

</details>

### 2. The X4

1. Back up the original firmware if you may want it back: `esptool.py --chip esp32c3 read_flash 0x0 0x1000000 x4-stock.bin`.
2. Download `inkdash-x4-<version>.bin` from the [latest release](https://github.com/quantumicrowave/inkdash/releases/latest) and flash it over USB with a web flasher, [xteink.dve.al](https://xteink.dve.al) or [CrossPoint's](https://crosspointreader.com/#flash-tools), as a *Custom .bin*.
3. The X4 shows two QR codes: the first joins its `inkdash-setup` WiFi, the second opens the setup page. Choose your WiFi there and enter the device token from **Connections** and the server's address. `http://<server's LAN IP>:8081` is the quickest; the web page's own address works too.

The first sync waits for the server to draw everything, then downloads it, which can take a few minutes with a lot of highlights or photos.

From then on firmware updates arrive over WiFi: in the X4's menu under *Firmware*, or from the **Device** tab. With *Offer new releases automatically* ticked, the X4 installs them by itself at its next sync if the battery is at 30 % or more. Update the container first: the server only offers firmware up to its own version. A new firmware that crashes three times before its first good sync is dropped, and the X4 goes back to the one before.

## Using the X4

| Button | Asleep | Awake |
|---|---|---|
| **Power** | Wakes it | Short press: the menu. Long press: sleep |
| **Front 1–4** | – | Show that button's dashboard |
| **Side** | – | What the small icons beside them say |

Only the power button can wake it. It goes back to sleep 45 seconds after the last press. While you browse, screens appear in quick black and white; the grays return when it sleeps.

The icon in the top-right corner is a **moon** when it's asleep, an **eye** when it's awake, the **WiFi** sign when it's connected, and **!** when what you asked for isn't on the card.

A dashboard you pick stays for a few minutes (*Device* tab), then the plan for the day takes over again.

**The menu:** *Sync now*, *Schedule* (what's on now and what comes next), *Firmware*, *WiFi setup*, *Format SD card*, *Restart* and *Power off*. During a sync, POWER stops it: the X4 keeps what it was showing and finishes about half an hour later.

Below 5 % battery the X4 shows an empty battery and stops syncing until it's charged.

## The web page

![The web page: a preview of the X4 on the left, the day and its rotations on the right](docs/web-ui.png)

The left side previews the X4, including its buttons. The tabs on the right:

- **Dashboards.** *New dashboard* offers the ones above, previewed with your own data. Each has a few settings, a front button if you want one, and a choice of what the side buttons do: previous, next, random or hide.
- **Rotations.** What the X4 shows by itself, below.
- **Highlights.** Lists that pick highlights by favourites, kind, length, book, author or tag. Click a highlight to hide it. Images, bare links, stray words and duplicates are left out, and the tab says why.
- **Art.** Your pictures, by upload, link or CSV file, in collections. Each can be cropped, rotated, labelled and tuned. Ten public-domain works come with it.
- **Photos.** Lists of Immich albums, and *On this day*. Photos have the same editor as art. When there are none for the day, On this day shows those from up to three days around it.
- **Device.** Sync times, orientation, firmware, what the next sync will change, battery, and a log of the X4's recent wakes.
- **Connections.** Keys, and the address and token for the X4.

The ☰ menu has the theme, the clock (12 or 24 hours), backup and restore, and the server's log. A backup holds your settings, dashboards, lists, art and hidden highlights, but not your keys.

### Importing art from a CSV

*Art → Import a CSV* adds many artworks at once. The first row names the columns, and each row after it is one artwork:

```csv
title,artist,year,location,image
"Impression, Sunrise",Claude Monet,1872,"Musée Marmottan Monet, Paris",https://example.org/sunrise.jpg
```

| Column | Also accepted as | |
|---|---|---|
| `image` | `url`, `link`, `picture`, `img` | Required: a direct link to the picture, up to 40 MB |
| `title` | `name`, `file name`, `filename`, `painting`, `artwork` | |
| `artist` | `painter`, `author`, `creator` | |
| `year` | `date` | |
| `location` | `place`, `museum`, `where`, `collection` | |

Columns can be in any order, and others are ignored. Commas, semicolons and tabs all work as separators, so files from Excel and Google Sheets do too. Obsidian's `[[links]]` and `![](image links)` are understood. The server downloads each picture once, adds it to the collection you have open, and tells you which ones failed. Artworks you already have, with the same title and artist, are skipped.

### Rotations and the day

A **rotation** is a group of dashboards that take turns, each for as many minutes as you set. When one comes round it shows its next highlight, artwork or photo, unless you set it to *stay* where you left it.

The **day** is a bar from midnight to midnight, split into parts, and each part plays one rotation or nothing. Click a part to see what the X4 shows at that moment.

Changes made anywhere in the web page reach the X4 at its next sync (06:00, 12:00 and 18:00 unless you change them), or at once with *Sync now*.

**Battery:** the X4 has to stay powered while it sleeps, for the timer to wake it, so a charge runs down overnight too. On top of that, every sync and every change of screen costs some.

### If a sync fails

The X4 tries again after 15 minutes, then 30, 60 and every two hours. If only some screens didn't download, it gets the rest half an hour later. Its plan reaches past the third sync ahead, so it carries on meanwhile. If Readwise or Immich can't be reached, their dashboards keep the screens they had for up to a day. If the SD card is full, the X4 deletes the screens it no longer needs; when that isn't enough, it keeps what it has and says so.

The *Device* tab says when the X4 missed a wake or restarted on its own.

## Your own layouts

*New dashboard → Blank layout*, or edit any dashboard under *Layout*. A dashboard is a grid with widgets on it:

```yaml
name: Morning
grid: [12, 8]             # columns, rows
style: {padding: 16, gap: 12}
widgets:
  - type: weather
    area: [0, 0, 8, 8]    # column, row, width, height
  - type: reading_streak
    area: [8, 0, 4, 8]
    title: Reading
    options: {weeks: 10}
```

Widgets: `air`, `art`, `divider`, `header`, `immich`, `on_this_day`, `reading_session`, `reading_streak`, `readwise_highlight`, `sky`, `text`, `weather`. The editor lists the options of each. The side buttons follow the first widget that has items to step through.

## Files

Everything is in `/config`, as text you can edit by hand; changes are picked up by themselves.

```
settings.yaml          the device, buttons, rotations and the day
dashboards/            one file per dashboard
highlight-lists.yaml   highlight lists
photo-lists.yaml       photo lists and On this day
art/                   pictures, labels and collections
secrets.yaml           keys and tokens
firmware/              the firmware offered to the X4
data/                  caches, drawn screens, and the last 20 versions of each file you saved
```

## How it works

- The server draws each screen as an image in the panel's four grays and packs it for the display. A screen's name is a fingerprint of its content, so a sync downloads only what is new.
- Every item a side button can reach is on the card already, and so are the screens for later: the weather every two hours, "today" turning into "yesterday" at midnight, and tomorrow's photos for *On this day*.
- The X4 sleeps between changes and wakes by timer. Each wake is written to a log that goes to the server at the next sync, and the server compares it with the plan.
- What leaves your network: requests to Readwise with your token, to Open-Meteo with the place you chose, to the sites your book covers and linked pictures are on, and to GitHub for new firmware. Nothing is changed in Immich; in Readwise, only the Daily Review is marked done.

## Development

```
server/     Python (FastAPI, Pillow); the web page in inkdash/web is plain HTML, CSS and JavaScript
firmware/   C++ (Arduino on the ESP32-C3, FreeInk SDK), built with PlatformIO
deploy/     Unraid template, Docker Compose file, SWAG configuration
```

```sh
pip install -r server/requirements.txt
INKDASH_CONFIG=./config python -m inkdash.serve   # from server/

python server/tests/test_core.py        # the server, against canned answers, no network
python server/tests/test_x4_plan.py     # the server's plan, played by the X4's own code (needs g++)
python server/tests/ui_test.py          # the web page, needs Playwright and Chromium
python server/tests/render_samples.py   # draws every dashboard into server/samples

cd firmware && ./scripts/get_sdk.sh && pio run -t upload
```

A push to `main` runs the tests, then builds the image and, when the version is new, a firmware release. The [changelog](CHANGELOG.md) lists what changed.

## License

inkdash is in the public domain, under [the Unlicense](LICENSE): do what you like with it. That covers inkdash's own code and text; the fonts, icons and libraries it uses keep their own licences.

## Credits

- [FreeInk SDK](https://github.com/Free-Ink/freeink-sdk) for the display, buttons and power, and CrossPoint, whose partition layout inkdash uses.
- Weather, air quality and pollen from [Open-Meteo](https://open-meteo.com), free for non-commercial use.
- Example artworks from The Met's Open Access collection (CC0), [listed here](server/inkdash/example/art/README.md).
- Inter and Literata (SIL Open Font License) and Material Design Icons (Pictogrammers Free License); the licences are in [`server/inkdash/fonts`](server/inkdash/fonts).

Not affiliated with Xteink, Readwise or Immich.
