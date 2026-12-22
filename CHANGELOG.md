# Changelog

Server (Docker image) and X4 firmware share version numbers. Each `firmware-v*` release on GitHub carries the notes for its version.

## [1.15.0] - 2026-12-22

Server and X4 firmware 1.15.0. Update the server first.

- X4: the schedule showed codes (*18%3A00*) when the firmware was updated before the server. The server now only offers firmware up to its own version, the X4 syncs on the first start of any new firmware, and it never shows a schedule it can't read.
- X4: a full SD card is dealt with. Screens that are no longer needed are deleted first, to make room; if that isn't enough, the X4 stops downloading, keeps what it has, and says so on its screen and on the Device tab. The lists on the card are only replaced once the new ones are completely written, also when the connection drops halfway.
- X4: finishing the Daily Review shows the WiFi icon while the server is told, then the eye again, and WiFi goes off.
- X4: asleep, the X4 no longer stays on *Review complete*: the next dashboard of the day takes over at once. The front button still brings it back.
- *Review complete* is just the tick, the title and the date, centred.
- X4: a new firmware that crashes three times before its first good sync is dropped: the X4 goes back to the one before by itself, and doesn't install that version again unless you ask for it.
- X4: when only some screens download, the rest are fetched half an hour later instead of at the next sync time.
- On this day has tomorrow's photos ready on the X4 and changes at midnight, not at the morning's first sync. Hiding one after midnight hides that photo.
- The server image has a tag for each version besides `latest`, to go back to.
- The X4's decisions (what to show, when to wake) are tested on a computer, on their own and with the server's real plan, and nothing is published unless the tests pass.
- X4: the storage reading next to *Format SD card* is gone.
- Web page: messages and *Undo* appear at the top of the window.
- *Import a CSV* on the Art tab says what the file should look like, with an example to download, before asking for it.
- CSV files separated by semicolons or tabs, or saved by Excel in the Windows encoding, are read too. Rows without a picture link are counted in the result, and a file without the right columns says which ones it found.

## [1.14.0] - 2026-12-22

Server and X4 firmware 1.14.0. Update both: the X4's schedule and its Daily Review report need the new server.

**The X4**
- Fixed the crash at the end of every sync (1.11 to 1.13): the network connection was freed while still in use.
- The side-button icons belong to the dashboard on screen; after a front button they were the previous one's.
- Finishing the Daily Review no longer freezes the buttons or puts the X4 to sleep: the server is told in the background, and if that fails, at the next sync.
- New firmware is installed before any screens are downloaded, and the X4 then syncs by itself.
- New sync and firmware screens, with steps, a progress bar and the time left.
- POWER stops a sync, also with a short press. The X4 keeps what it was showing and finishes half an hour later.
- *Schedule* in the menu (it was *Today*) shows what's on now and next, and opens a full screen with the rest of today and tomorrow. Long names are wrapped or cut to fit.
- A failed sync is tried again after 15, 30, 60 and then every 120 minutes. The wait used to grow up to 8 hours, and crashes counted. A server that is still drawing is asked again after 5 minutes.
- Timed wakes without WiFi run at half the clock speed. The log is twice as long and has the battery voltage and the seconds awake for each wake.

**Photos**
- *Photo albums* and *On this day* are two templates (they were one, *Immich photos*). On this day has a fixed place on the Photos tab with settings of its own, and photo lists are only albums. Existing lists and dashboards are converted, with their edited and hidden photos.
- On this day shows photos from up to three days around it when there are none for the day, and a quiet page when there are none at all.
- A list with many edited or hidden photos loads again ("NetworkError when attempting to fetch resource"): the page sent the whole list in the web address, which proxies cut off at about 8 KB.

**Reliability**
- When Immich or Readwise can't be reached (while they restart, say), their dashboards keep their last screens for up to a day. An error page used to replace them on the X4, and everything was downloaded again afterwards.
- The plan reaches past the third sync ahead, so the X4 carries on when two syncs fail.
- Missed wakes are counted only where the X4's log reaches and only for changes of screen, so there are fewer false alarms.
- *Refetch all data* also redraws the X4's screens and looks up today's photos again.
- Saved versions of files are kept per file: saving *art* could delete old versions of *art-2*.
- The estimate of days left on the battery isn't thrown off by the reading jumping a step up and down.

**Clean-up**
- inkdash is in the public domain, under the Unlicense.
- Settings from 1.10 and earlier are no longer converted: update from 1.11 or later.
- Unused code, addresses and styles removed; the deploy files, README and pictures brought up to date.

## [1.13.3] - 2026-12-20

Server only.

- Photos can have a hide button too (*Discard · Next* or *Discard · Random*): a photo hidden on the X4 leaves its photo list, and the Photos tab lists it under *Hidden*.
- Readwise Books: *About the book* shows the blurb's first sentence or two, never smaller than 16 px, instead of the whole blurb squeezed into small type.

## [1.13.2] - 2026-12-20

Server only.

- A picture with its label beside it now runs from the top of the screen to the bottom whenever the label can make do with 170 px or more (it used to take a fixed 230 px, which left paintings like Matisse's *The Red Studio* with white over and under). The label takes whatever room is left, up to 300 px, and goes under the picture only when that leaves the picture bigger. A picture much wider than the screen still leaves white on two sides unless its fit is *Fill the screen*.

## [1.13.1] - 2026-12-20

Server only; the X4 stays on firmware 1.13.0.

- Art and photos fill the whole screen, edge to edge, as the artwork editor's preview always showed them (the X4 used to keep a margin all round and a strip at the top, so pictures came out smaller with white over and under). The X4's status icon sits in the top-right corner; the label keeps clear of the edges. The editor previews the full screen, in portrait too.
- The preview no longer shows *Invalid image request* when you click quickly (a day part, the side buttons): only the newest picture is drawn.
- *On this day* photo lists: the 30 searches (one per year) run a few at a time and are kept for a few hours; a year that fails is skipped instead of failing the list. Photos are downloaded from Immich once each, four at a time, and no longer crowd everything else out of the server's cache, which made the grid's pictures fail and vanish.
- While photos are downloading, the Photos grid stays put and only the count moves.
- An error without a message now says what the server answered (e.g. a proxy timeout).

## [1.13.0] - 2026-12-20

Server and X4 firmware 1.13.0.

**Reliability.**
- X4: firmware 1.11 and 1.12 crashed during every sync with the server reachable, most likely by running out of stack (the plan got bigger in 1.11). The crash restart then looked like a button press (*awake (button)* in the log), lost what the X4 knew, so the next timed wake synced again and crashed again: the X4 stayed on WiFi and awake instead of following the day. The stack is twice as big now and the plan is read without using it.
- X4: what it knows now survives a crash restart (it used to be wiped), and the log says where a crash happened (*started: crash while sync: reading the manifest*). A crash during a sync counts as a failed sync, retried after 15 minutes, then 30, 60…, instead of on every wake.
- X4: a firmware download that fails is retried at the next two syncs (it used to be tried once per version), waits up to 30 s for the server, and is logged with the reason.
- The server checks the X4's log against the wakes the plan asked for: *Last report → Wakes* and the header chip say how many were missed and whether it restarted on its own.
- The server redraws only the dashboards whose settings or data changed (all of them at least every 3 hours, and after any change you make).

**Content.**
- Photo lists can play *On this day*: photos taken today in earlier years, from the whole Immich library.
- A click on the day bar shows on the preview what the X4 shows at that moment.

**Web UI.**
- Deleting a dashboard, rotation, artwork, collection or list no longer asks first: *Undo* stays on screen for 8 seconds.
- A search box on the Highlights tab looks through the text, book and author of every highlight in the list, shown, hidden or filtered.
- ☰ → *Back up* downloads your settings, dashboards, lists, art library with your pictures and hidden highlights as a zip (not your keys); *Restore a backup…* checks it all before replacing anything.
- Side buttons are chosen as one preset for both: Previous · Next, Previous · Random, Random · Next, Random · Random, Discard · Next and Discard · Random (highlights), or Nothing.
- The tabs come in three groups, set apart by dividers: Dashboards and Rotations; Highlights, Art and Photos; Device and Connections. The X4 tab is now Device.
- The bundled art collection is called *Default* (it was *Public domain classics*).
- Selecting artworks no longer redraws the grid, and thumbnails are kept until an artwork changes, so pictures don't reload on every click.
- The preview's controls are one bar under the X4: the screen and side buttons on the left, *4 grays · Quick B&W* and *Icons* on the right, what the X4 holds below.
- *Refetch all data* moved down the ☰ menu, above *Logs*.
- The highlight and photo grids show one group at a time, with its count: *Shown*, *Hidden* and *Filtered* for highlights, *Shown* and *Hidden* for photos, so hidden ones no longer mix in with what plays.
- A photo list's albums are chosen in a window with each album's cover and photo count, and change only when you confirm it.
- The web UI is split into a style sheet and five scripts (`web/js/`), and `tests/ui_test.py` checks it in a browser at desktop and phone widths.

## [1.12.0] - 2026-12-20

Server and X4 firmware 1.12.0.

- **Rotations** have their own tab, after Dashboards, with the day above them. Each rotation takes two lines; the explanation is said once. A dashboard alone in a rotation shows *next every … min* (how often it moves on) or no timer at all when it stays or always shows its latest. Rotation names read properly in dark mode.
- **Side buttons** are chosen per dashboard: previous, next, **a random one**, hide (highlights), or nothing. The X4 shows a die for random.
- **Import a CSV** of artworks on the Art tab (title, artist, year, location, image link; Obsidian links and images understood; Wikimedia `thumb.` links fixed; duplicates skipped).
- **Photos:** every photo of every list is downloaded to the server (new ones within minutes). Each list has settings for all its photos (fit, label, dithering, colour filter), and a click on a photo opens the editor, as for art: crop, rotate, title, date, tones, leave out.
- Cropping starts with a **Crop** button; the box is hidden otherwise.
- The preview leaves out the side-button icons unless *side-button icons* is ticked.
- No coloured dots by dashboards; the X4 tab's cards fill the width.

## [1.11.0] - 2026-12-20

Server and X4 firmware 1.11.0.

- **The day, redone.** Rotations (dashboards taking turns) are defined once and the day is a bar split into parts, each playing a rotation or nothing: drag the divisions, split and remove parts; parts can't overlap. A rotation in two parts carries on from one to the next. The 1.10 timeline is converted once.
- The X4 tab **saves as you go**; its Save button is gone. A new **At the next sync** card says what the X4 will download and delete, which dashboards and settings change, whether it installs firmware, and what it shows until the sync after.
- **Photos tab:** photo lists of one or more Immich albums, with order, fit and caption, a grid of the photos as the X4 shows them, and photos you can leave out. An Immich dashboard plays a list.
- **Immich 3:** album photos come through the metadata search (the album no longer lists them), so albums no longer look empty. The Connections tab checks Readwise and Immich when you save, says what's wrong in words (with the container name to use inside Docker), and lists the permissions an Immich key needs: `album.read`, `asset.read`, `asset.view`. Templates whose connection doesn't work can't be picked in the gallery.
- A dashboard whose highlight list, collection or photo list was deleted plays the first one there is instead of showing an error.
- Day at a glance: this week's reading as seven days, the condition without a wrapped "feels" line.
- X4: a *Today* screen in the menu with the parts of the day still to come; *Orientation* and the *Web UI* QR code are gone from the menu (orientation stays in the web UI); the divider runs the menu's full height; the menu opens at once (it no longer adds up the SD card's free space, which took seconds on a big card).
- X4: after a crash, a watchdog or a voltage dip the X4 carries on with the plan asleep instead of waking as if POWER was pressed, and every start is logged with its reason; button wakes and timed wakes with nothing to change are logged with the time to the next wake.

## [1.10.0] - 2026-12-18

Server only; the X4 stays on firmware 1.9.0.

- **A new web UI layout:** tabs for Dashboards, Art, Highlights, X4 and Connections. The Data sources tab and the Button 1–4 tabs are gone. The Dashboards tab lists every dashboard with its front button; *New dashboard* opens a template gallery with each template previewed full size on the X4. A dashboard's settings have a *Front button* select.
- **Art is one pool of artworks** with collections pointing into it (`/config/art/library.yaml`; the old `collections.yaml` is converted once). The artwork editor has title, artist, year and place fields, ‹ › that save and move on, a crop box with corner handles that is always there, *Fit the X4*, *Clear crop*, and a tone *Reset*.
- **Highlight lists** (`/config/highlight-lists.yaml`): rules for source, kinds, length, books to keep or leave out, authors and Readwise tags, on their own tab with the highlights they let through. A Readwise Highlights dashboard just picks a list.
- New dashboards: **Day at a glance**, **Sky** (sun, daylight, golden hour, moon, solstices), **Air and pollen** (Open-Meteo) and **Immich album**.
- Colour in the web UI: one per kind of dashboard, green/amber/red status chips, warmer grays. The dark theme picked by hand now applies whatever the system's setting.
- Fewer tooltips and shorter help. The sync times reformat when switching 12/24-hour time.

## [1.9.5] - 2026-12-18

Server only; the X4 stays on firmware 1.9.0.

- Day timeline: **each dashboard has its own minutes** on screen (15 by default) instead of one timer per block, and a line under each block says what its timers do: dashboards taking turns, or one dashboard alone moving on to its next screen every so often. Blocks can be **reordered** (▲ ▼; where blocks overlap the upper one wins) and **duplicated**. The old per-block `every` is ignored.
- The preview has a **4 grays / Quick black & white** switch: the dashboard as the X4 shows it asleep and on timed wakes, or as it shows it while you browse.
- A Readwise Highlights dashboard's grid of highlights opens in a window ("Show them"), with the count in its settings.

## [1.9.4] - 2026-12-18

Server only; the X4 stays on firmware 1.9.0.

- **Art is your own pictures now.** The museum and Wikimedia searches are gone (each API kept changing what it allowed). A collection takes pictures you **upload** from your computer, or a **direct link** to a picture that the server downloads once; both are kept in `/config/art/uploads` and labelled by you (title, artist, date, where it is). Pictures no collection uses are deleted. Artworks that came from the museum searches are dropped from collections.
- A **Public domain classics** collection comes with inkdash: ten paintings and prints from the Met's Open Access collection (CC0), with their labels, in `/config/art/examples`.
- An Art dashboard whose collection was deleted says so in its settings ("no longer exists: choose one"); before, picking the first collection in the list didn't count as a change and wasn't saved.
- The day timeline's from/to boxes follow the 12/24-hour setting (they were the browser's own time pickers), and take "22:00", "10pm" or "10:30 pm".
- Collection cards show each artwork's title and artist instead of its file path.

## [1.9.3] - 2026-12-18

Server only; the X4 stays on firmware 1.9.0.

- Art labels say where the piece is, not which API it came from: for a Wikimedia Commons picture, the collection Wikidata gives for the artwork (for example "Rijksmuseum"), with the picture's licence only when it isn't public domain; "Wikimedia Commons" only when Wikidata doesn't know. The Met's label adds "New York". Saved artworks get the new label once, at their next showing.

## [1.9.2] - 2026-12-18

Server only; the X4 stays on firmware 1.9.0.

- Template names: **Readwise Highlights**, **Readwise Daily Review**, and **Readwise Books** (was Reading). A dashboard keeps the name it was saved with. On the X4 a Daily Review highlight's label reads "Daily Review".
- A dashboard made from a template in the Library ("New from a template…", or "In the library" on a data source) now follows the template, with its settings form (source, filters, place…), instead of being a frozen copy of the layout without one. (Older frozen copies stay as they are: delete one and make it again.)
- Art collections work from disk: every artwork's picture and label are saved for good in `/config/art/saved` the first time it is shown or previewed, so after a restart or an update no museum is asked again (before, the labels were only kept in memory and the pictures in a cache that could be trimmed). Taking an artwork out of every collection deletes its copy.
- Art: Wikimedia Commons pictures are fetched at its standard thumbnail widths (1280 for the X4, 500 in search results); since 2026 it refuses other widths. When a museum or image host refuses, the message now says what it answered (for example the Art Institute of Chicago's bot check, which has blocked image downloads by servers since December 2025), and an artwork that can't be used says why instead of a bare server error.
- Web UI: the Library is the last cell of the Button 1-4 control instead of a separate button (with how many dashboards there are). On a computer the five cells share the width, each dashboard's name under its button; on a phone the buttons are a 2 x 2 grid with the Library across the bottom.
- Web UI: choosing an empty button (a tab, or a front button on the X4 picture) now marks that front button green too.
- The Library lists every dashboard (on a button, on the day timeline, or neither), so one that is only on the timeline can be opened and changed; a dashboard's name in a timeline block opens it too.
- No more migrations of old configurations: until 2.0 an update may expect a fresh start (settings, dashboards and collections keep working as the web UI writes them now).

## [1.9.1] - 2026-12-18

Server only; the X4 stays on firmware 1.9.0.

- Two Readwise templates again, since they behave differently: **Readwise highlights** (favourites or everything, kinds, lengths, the grid, a side button to hide one) and **Readwise daily review** (today's review, back and forth, *Review complete* at the end). Daily Review dashboards made with 1.9.0 move to the new template by themselves.
- A **quality filter** for Readwise highlights: highlights that are only an image or a link, hardly any words, or a duplicate are always left out, and *Shortest* (6 words by default) leaves out stray words. What's left is shown as read: images and bare links dropped, links reduced to their words, markdown emphasis gone. The grid's *show left out* lists what the filter skips, each with why.
- The weather's **place and units** are set on each Weather dashboard (search a town in its settings) instead of on the Weather data source; existing Weather dashboards keep the place and units they had. The header widget no longer shows the place name unless given a title.
- The Settings tab no longer has *Time and language*: the time zone is the container's `TZ` variable (the Unraid template and docker-compose already set it; UTC without one), and custom day and month names are gone (English names, as before by default).
- **12- or 24-hour times** (☰ → Time), for everything: the web UI, and on the X4 the weather's hours, sunrise and sunset and rain times, reading session times, and the sync times in its menu. The *Sync at* box takes either ("6pm", "18:00").
- Web UI: the ☰ menu's Theme and Time are submenus (flying out on a computer, opening in place on a phone); *Refetch all data* explains itself in a tooltip instead of a line of text. *Show widget areas* moved into the Layout (YAML) section, and closing that section takes the areas off the preview.
- Web UI: on phones the top bar is name, config and menu on one row, with smaller X4 chips on a full-width row under it (the firmware version is on the Device tab).
- Web UI: on phones the four front-button tabs are a tidy 2 x 2 grid instead of wrapping into uneven rows; long names end in "…" (hover for the full one).

## [1.9.0] - 2026-12-18

Leaner: inkdash is now for things that change a few times a day (highlights, reading, weather, art), and everything in it is meant to be tested and used.

Removed
- Plugins (custom widgets), your own data sources and your own templates. Your own dashboards stay: change a template's layout, or draw a static one.
- Home Assistant, the Current book template, the `image_url` and `device_status` widgets. Dashboards that used them are moved to `data/backups` on the first start.
- The on/off switch for each data source: a built-in source is always on.
- Per-dashboard refresh intervals and side-button settings, schedule rules, `rotate_minutes`, quiet hours, "Sync every" and the black-and-white-first delay. The 1.9 migration turns schedule rules into timeline blocks.

New
- **Day timeline** (Settings): time blocks, each with a group of dashboards that take turns every N minutes. In each block a dashboard either *moves on* (its next highlight or artwork each time it comes round) or *stays* where you left it on the X4; the Daily Review stays unless you change it, and starts from its first highlight each morning. One place instead of each dashboard's rotation plus schedule rules. A bar shows the day, the sync times and now.
- **Sync times** (Settings), `06:00, 12:00, 18:00` by default, instead of an interval; no more midnight sync. The new Daily Review arrives with the morning sync.
- **One Highlights template** (Daily Review is one of its sources): from the Daily Review, favourites or everything; only some kinds (books, articles, tweets, podcasts, supplementals); only those up to N words. Its settings show a **grid of every highlight that passes**, in the X4's order: click to hide one from inkdash for good, or to bring it back.
- X4 side buttons by template: Highlights hide the one on screen for good (it reaches the server at the next sync) / next; the Daily Review goes back and forth, and past its last highlight shows a *Review complete* screen and syncs at once to mark the review done in Readwise. While the X4 is awake, small icons by the side buttons say what they do; asleep, the screen is just the dashboard.
- **Weather drawn ahead** every two hours between syncs: the hourly strip starts at the right hour, and today's range and the days move on at midnight. The dashboard's settings say how many frames are drawn ahead and what that means. "Today" in a reading session turns into "yesterday" at midnight the same way. Three days by default; bigger text (range, rain, wind, sunset, the hourly strip).
- The reading streak counts up to yesterday: not having read yet today never breaks it.
- The button hold (how long a dashboard picked on the X4 stays before the timeline takes over) is 5 minutes by default instead of 30; a setting left at the old 30 becomes 5.
- Logs download as text files: the server's (☰ → Logs) and the X4's wake log (Device tab).

Changed on the X4
- The 4-grays / black-and-white setting is gone (Settings tab and the X4's menu): every frame has 4 grays and a quick black-and-white version for browsing, so black and white had nothing left to offer.
- Browsing is always in quick black and white; the 4 grays are drawn on timed wakes and once, just before it sleeps (no more gray redraw a few seconds after each press).
- Waking shows the eye and the side-button icons at once, and going back to sleep the moon, by updating just those windows (a full redraw at sleep only where the icons covered gray).
- Each dashboard remembers where you left it; the server hears of it at the sync, so a dashboard that stays carries on from there.
- The menu's *Sync every* is gone; *Sync now* shows the sync times.

Fixed
- The Reading dashboard crashed drawing a session recap (a text box with a fractional height).
- On phones, the mockup's front button lost its green as soon as it was tapped.

## [1.8.1] - 2026-12-17

- Web UI: on phones the preview no longer has a white band under the dashboard (the mockup's screen was stretched to the height of its front buttons).

## [1.8.0] - 2026-12-17

- When the battery runs flat, the X4 makes one last short connection before it stops syncing, and the web UI says "battery empty, charge it" instead of the X4 just going quiet.
- A failed sync is retried after 15 minutes, then 30, 60 and so on, never waiting longer than the sync interval.
- The X4 chip in the web UI says when the X4 last synced and when it syncs next (changes made here reach it then, or at once with Sync now).
- The X4 measures how far its sleep clock drifts between syncs (it runs on the chip's RC oscillator) and corrects both the time and its sleep lengths, so highlights and artworks change on time even late in a long sync interval. The wake log shows the measured rate.
- X4 corner: icons only, no words. Moon asleep, eye awake, a WiFi icon while connected, "!" when what you pressed for isn't on the card (or the button is empty). Being offline is how it normally works now, so it is no longer flagged.
- The X4 turns WiFi on only every few hours ("Sync every", 3 h by default, in Settings and the device menu; it replaces "Refresh every" minutes) and just after midnight for the new day. Each sync brings a plan of when highlights and artworks change and when the schedule switches dashboards; timed wakes in between follow it from the SD card without WiFi, which is where most of the battery went. Quiet hours mean no wakes at all. Dashboards no longer have their own refresh interval.
- The X4 keeps a short log of its syncs and timed wakes in its internal flash (when, WiFi time, how long the server took, frames downloaded or failed, what it showed, battery) and sends it with each sync; the Device tab shows it, newest first, in your timezone.
- Device tab: how much of the SD card inkdash uses, and roughly how many days the battery has left at the rate it has drained since its last charge.
- The server prepares the X4's frames in the background after any change, shortly before the X4 is due back, and every 10 minutes, so a sync rarely waits for drawing.
- Readwise Reader no longer supplies books or reading data: the streak and reading sessions come only from the Readwise Books API, highlights from the highlights API. A Books API problem shows as an error instead of quietly switching to Reader. Reader is used for one thing: the word count of a book whose Books edition has none.
- Reading sessions show words read and words per minute: how far the position moved times the book's word count (the Books edition's, else the same book in Reader, else its pages at 275 words, marked ≈), over the session's reading time. The Books API has no such figure itself.
- Templates: Highlights shows only your favourites (Daily Review keeps its own template). Current book is gone for now.
- Reading: the streak calendar sits at the bottom of its space; any spare room goes above it, under the session.
- Web UI: the mockup's front buttons switch the preview again (without changing the settings below); the Button 1-4 tabs change both. The corner menu stays in the top-right corner and inside the screen on phones.
- X4: sleeping from the menu (long POWER) no longer leaves the menu on screen; the dashboard comes back with the moon. Waking with POWER only wakes: holding it while waking no longer opens the menu, so a long press never looks like "it went to settings".

## [1.7.1] - 2026-12-17

- Fix: the X4's first sync after updating to 1.7.0 could leave it stuck on the "Updating" screen. The server drew every frame (hundreds, with a full highlight pool) before answering, so the X4 gave up waiting; the drawing also kept the server from answering anything else. The server now draws in the background and off its main loop, answers within 15 seconds, and tells the X4 how far it has got.
- The X4 says what it is doing during a sync ("Connecting to WiFi", "Asking the server"), waits on a first sync with a count of the frames being prepared, and POWER cancels that wait or stops a long download (the rest comes next time).
- The X4 never clears its SD card because a sync answer listed no dashboards.
- The web UI shows "Preparing frames for the X4: 120 of 530" while that runs.

## [1.7.0] - 2026-12-17

- Dashboards with several screens say how many: "8 screens · 1.5 MB on the X4" in the dashboard's settings, and "Screen 1 of 8" under the preview. Templates where the number is a choice have a setting for it: Reading sessions (default 3), Books (5), Highlights (up to 500) and weather Days (7). Where it follows the content (an art collection, today's Daily Review), it's shown but not a setting.
- Under the preview: how many frames the X4 keeps, their size on its SD card, and how much a sync from scratch downloads.
- X4 menu: Format SD card (press Select twice). Erases and reformats the whole card; the next sync downloads everything again.

- **The X4 keeps everything on its SD card and works offline between syncs (firmware 1.7, an SD card is required).** On each timed wake it downloads every dashboard it can show (the four buttons and scheduled ones) with all the items its side buttons step through: every artwork of a collection, the highlight pool, the last three reading sessions, the week's weather. Only frames that changed are downloaded, compressed (text frames shrink about tenfold), and frames nothing refers to any more are deleted. A manual wake doesn't touch WiFi: front buttons switch dashboards and side buttons step through items straight from the card, in quick black and white, then 4 grays. What you pick is told to the server at the next sync and kept for the hold time (Settings). "Press again to refresh" is gone; the menu's **Sync now** (formerly Connection) fetches everything on demand. Settings changed in the menu connect when picked and sync when you leave the menu.
- Server: `GET /api/device/manifest` and `GET /api/device/item/<key>` for this; frames are rendered once per change and kept compressed under `data/frames/`. Item numbers are stable (a highlight keeps its number when the hourly rotation moves on), so saved frames stay valid. Reading sessions: a `sessions` option (3 by default) for how many the side buttons step through.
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
