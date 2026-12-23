# Changelog

Server (Docker image) and X4 firmware share version numbers. Each `firmware-v*` release on GitHub carries the notes for its version.

## [1.15.1] - 2026-12-23

Server and X4 firmware 1.15.1. The server only changes its version number, so that it offers the firmware.

- X4: the SD card is deselected and its lines are held still while the X4 sleeps, instead of left floating, which can keep the card awake. Meant to slow down the battery's drain during sleep; how much it helps isn't measured yet.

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
- Fixed the crash at the end of every sync: the network connection was freed while still in use.
- The side-button icons belong to the dashboard on screen; after a front button they were the previous one's.
- Finishing the Daily Review no longer freezes the buttons or puts the X4 to sleep: the server is told in the background, and if that fails, at the next sync.
- New firmware is installed before any screens are downloaded, and the X4 then syncs by itself.
- New sync and firmware screens, with steps, a progress bar and the time left.
- POWER stops a sync, also with a short press. The X4 keeps what it was showing and finishes half an hour later.
- *Schedule* in the menu shows what's on now and next, and opens a full screen with the rest of today and tomorrow. Long names are wrapped or cut to fit.
- A failed sync is tried again after 15, 30, 60 and then every 120 minutes. A server that is still drawing is asked again after 5 minutes.
- Timed wakes without WiFi run at half the clock speed. The log is twice as long and has the battery voltage and the seconds awake for each wake.

**Photos**
- *Photo albums* and *On this day* are two templates. On this day has a fixed place on the Photos tab with settings of its own, and photo lists are only albums. Existing lists and dashboards are converted, with their edited and hidden photos.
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
- Unused code, addresses and styles removed; the deploy files, README and pictures brought up to date.
