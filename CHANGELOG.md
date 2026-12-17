# Changelog

Server (Docker image) and X4 firmware share version numbers. Each `firmware-v*` release on GitHub carries the notes for its version.

## [Unreleased]

- X4: downloads run in the background while awake, so every button press is read at once instead of being lost while a frame downloads. A front button shows that dashboard's saved frame immediately; pressing it again refreshes it, with the busy dots at once. Side presses show a counter in the corner ("+2") and are sent together; a newer press cancels the download it makes obsolete, and only the frame you ended on is shown.
- Server: side presses sent together move that many items (previous / next).
- Web UI: the front buttons on the X4 picture no longer open their dashboard's page (Button 1–4 above the editor still do).

## [1.6.0] - 2026-12-17

- Readwise: chapter and section headings (highlights carrying the `.h1`–`.h6` heading tags, which Readwise Books adds for chapters) no longer show up as highlights, in rotating highlights, the Daily Review or a session's latest highlight.
- Art fetching is gentler on the museums: images are kept on disk once fetched, search thumbnails are small, requests to one host go one at a time with a pause between them (the Art Institute allows about 60 a minute), and after a refusal inkdash leaves that host alone for 20 minutes instead of asking again.
- Art searches are kept on the server for a week; opening a source shows its last search without asking the museum again, and the source list no longer shows the query.
- Search results whose image doesn't load can't be previewed or added; the page says why.
- The artwork editor clears the previous artwork when it opens, and a late render of it can no longer replace the new one.
- Tabs: Settings comes before Device.
- Quick browsing (firmware 1.6): front and side button presses show a dithered black-and-white frame with a fast refresh, and the same frame turns 4-gray after a few seconds without a press (Settings → "While browsing, show black and white first", 3 s by default, 0 to turn it off). Before sleeping the X4 always finishes in 4 grays. The server sends this plane as a fourth part of each frame; older firmware gets the usual three.
- A second port, 8081, serves only the X4's endpoints (token protected) and `/healthz`, nothing else. Map it to the LAN and point the X4 at `http://<server IP>:8081` for plain-HTTP fetches without TLS or the proxy, while the web UI on 8080 stays reachable only through SWAG. `DEVICE_PORT=0` turns it off. The Unraid template now maps 8081 and leaves 8080 unmapped by default.
- The X4 menu's Web UI QR code points at where you open the web UI, even when the X4 itself uses the LAN port.
- The status corner says "no server" (WiFi works, the server doesn't answer) instead of "offline", next to "no WiFi" (the X4 couldn't join the network).

## [1.5.0] - 2026-12-17

### Web UI
- A menu in the top-right corner: refetch all data, light / dark / automatic theme, the server's logs, and an about window.
- The old Device tab is split in two. **Device** shows firmware, the X4's last report and how it connects. **Settings** has display, refreshing, time and language, and the schedule.
- Confirmations, names and choices are asked in the page itself instead of the browser's pop-ups, which browsers can block.
- The **Library** holds what is yours: dashboards you drew or changed, and your own templates. A dashboard made from a template and left as it is lives on its button only and goes away when you take it off.
- "Save as template" asks which data source the template belongs to, and the template appears under Your templates.
- Plugins (`.py`) can be uploaded from Data sources, on their own or straight into one of your sources; plugin files are listed with their widgets and errors, and can be removed.
- Side buttons: a dashboard's settings say what its side buttons do there, and hide the setting when nothing on it reacts to them.
- Colours are a device setting only; dashboards no longer have their own.
- Inserting a widget in the layout editor can be undone with Ctrl+Z.
- Art: picking a source opens it on the right with the search box on top and its last search; uploading your own image happens there too.
- An empty button's preview has the panel's real shape.
- Removed: `POST /api/ingest/reading` and its example.

### Dashboards
- Built-in templates follow the X4's orientation; Home and Reading have their own portrait layouts, and the weather widget lays itself out for portrait.
- Weather: the side buttons show the coming days (tomorrow, then the rest of the week), each with its hours, rain, wind, sunrise and sunset, and advice.
- Copies of templates from earlier versions whose widgets still match the template follow it again (for example an Art dashboard on a collection of your own), keeping your values.

### X4 firmware
- The menu is a list with sections (Connection, Display, System), the selected row inverted, values on the right, and small button hints next to the buttons. Connection says separately whether WiFi and the server answer.
- POWER while awake: a short press opens the menu, a long press sleeps. In the menu, POWER closes it.
- Waking up no longer redraws the screen before anything else: the buttons work at once, and the status corner changes with the first new frame (or after 1.5 s if WiFi is slow).
- The status corner uses its icon alone (moon, eye, dots); only problems ("offline", "no WiFi") add words.
- Below 5% battery the X4 shows an empty battery and a reminder, stops fetching, and checks every three hours until it is above 10%.

## [1.4.0] - 2026-12-17

- Templates belong to data sources and can ask for values (Home Assistant entities, an art collection, text); dashboards made from them follow the template.
- Switching a data source off hides its dashboards, empties their buttons and removes its widgets from the editor until it is back on.
- Your own data sources: name, keys, plugin widgets and templates.
- The Combined source and its Today and Art-and-a-quote templates were removed.
- Data source cards collapse; Art's collections and museum search open from the Art card.
- Firmware: a list menu with Connect now, Check for updates (with install), orientation, colours, refresh interval, WiFi setup, web UI, restart and power off; the status corner no longer names the dashboard.

## [1.3.0] - 2026-12-17

- Data sources tab (Weather, Readwise, Home Assistant, Art) replaces the Secrets and Widgets tabs.
- Dashboards tab with a page per front button, chosen on an X4 mockup with the buttons where they really are.
- Side buttons set per dashboard (previous, next, random, first, none).
- Art from Wikimedia Commons; artworks are previewed and tuned before they are added.
- Reading session with words read, pace and a mini cover; the reading heatmap is back.
- Firmware: status corner drawn into gray frames, QR codes for setup, a fuller menu with Connect now.
- Removed the Home Assistant calendar and the separate Readwise Books token.

## [1.2.0] - 2026-12-17

- One file per dashboard, a library of dashboards, and a schedule deciding what shows when.
- Device settings in the web UI, firmware updates from GitHub releases.
- Art studio: collections, crop, rotation, dithering and tone per artwork.
- Status corner on the X4.

## [1.0.0] - 2026-12-17

- First release: server-rendered 4-gray dashboards for the Xteink X4 with Readwise, Readwise Books, Home Assistant, weather and art widgets, plugins, and firmware that fetches, shows and sleeps.
