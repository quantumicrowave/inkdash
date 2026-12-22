// inkdash — Xteink X4 dashboard client.
//
// Everything a dashboard shows is drawn by the server; the X4 keeps a copy of every
// dashboard it can show, with all the items its side buttons step through, on its SD
// card. On timed wakes it syncs (downloads only the frames that changed, compressed)
// and shows what the server says; manual wakes work from the card alone, without WiFi,
// so switching dashboards and stepping through items is immediate.
//
// Orientation comes from the server (device.orientation, default landscape with the
// buttons on the right). Front buttons are numbered in reading order: top to bottom in
// landscape, left to right in portrait.
//   front 1..4   show that button's dashboard
//   side buttons step through its items (previous / next / random / hide, per dashboard)
//   power short  the device menu (Sync now, Schedule, Firmware, WiFi setup...)
//   power hold   sleep
// From deep sleep only the power button can wake the device (the front and side
// buttons sit on resistor-ladder ADC pins that cannot wake the ESP32-C3), so: press
// power, then navigate. The device stays awake for INTERACTIVE_TIMEOUT_MS after the
// last press, then sleeps; what you picked is told to the server at the next sync.

#include <Arduino.h>
#include <BatteryMonitor.h>
#include <BoardConfig.h>
#include <EInkDisplay.h>
#include <Fonts/FreeSans9pt7b.h>
#include <Fonts/FreeSansBold12pt7b.h>
#include <Fonts/FreeSansBold9pt7b.h>
#include <Fonts/FreeSansBold18pt7b.h>
#include <HTTPClient.h>
#include <HTTPUpdate.h>
#include <InputManager.h>
#include <LittleFS.h>
#include <SDCardManager.h>
#include <SdFat.h>  // FsFormatter
#include <PowerManager.h>
#include <Preferences.h>
#include <SPI.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <WiFiManager.h>
#include <XteinkDetect.h>
#include <driver/gpio.h>
#include <esp_sleep.h>
#include <esp_system.h>
#include <memory>
#include <esp_wifi.h>
#include <miniz.h>  // the ROM inflater: frames arrive zlib-compressed
#include <qrcode.h>
#include <sys/time.h>
#include <algorithm>
#include <vector>

#include "FbGfx.h"
#include "screens.h"

#ifndef FW_VERSION
#define FW_VERSION "1.14.0"
#endif
// The server reads this marker out of an uploaded firmware.bin to learn its
// version, so OTA never needs a hand-typed version number.
static const char INKDASH_FW_MARKER[] = "INKDASH_FW_VERSION=" FW_VERSION ";";

// ---- tuning ---------------------------------------------------------------
static constexpr uint32_t FRAME_BYTES = 800 / 8 * 480;  // 48000: one 1-bit plane
static constexpr uint32_t GRAY_FRAME_BYTES = 3 * FRAME_BYTES;  // B/W base + LSB + MSB planes (4 grays)
static constexpr uint32_t QUICK_FRAME_BYTES = 4 * FRAME_BYTES;  // + a dithered 1-bit plane for quick browsing
static constexpr uint8_t SLOTS = 4;        // front buttons
static constexpr uint32_t INTERACTIVE_TIMEOUT_MS = 45000;
static constexpr uint32_t WIFI_TIMEOUT_MS = 12000;
static constexpr uint32_t DEFAULT_SLEEP_S = 1800;
static constexpr uint32_t MIN_SLEEP_S = 60;
static constexpr uint32_t MAX_SLEEP_S = 24 * 3600;
static constexpr uint32_t LONG_PRESS_MS = 1200;
static constexpr uint8_t FULL_REFRESH_EVERY = 12;  // timer refreshes between full (de-ghosting) refreshes
static constexpr const char* PORTAL_SSID = "inkdash-setup";

// ---- hardware (Xteink X4 pinout) -----------------------------------------
static constexpr int8_t EPD_SCLK = 8, EPD_MOSI = 10, EPD_CS = 21, EPD_DC = 4, EPD_RST = 5, EPD_BUSY = 6;
static constexpr int8_t SPI_MISO = 7;
static constexpr gpio_num_t BATTERY_LATCH = GPIO_NUM_13;  // HIGH keeps the battery connected

EInkDisplay display(EPD_SCLK, EPD_MOSI, EPD_CS, EPD_DC, EPD_RST, EPD_BUSY);
InputManager input;
FbGfx gfx(display);
Preferences prefs;

// ---- state kept across deep sleep (RTC memory) ----------------------------
enum class Status : uint8_t { None, Asleep, Awake, Loading, Offline };

struct RtcState {
  uint32_t magic;
  uint8_t dash;           // dashboard on screen: 0-3 = front button, 4+ = scheduled (no button)
  int16_t item;           // its item (side buttons)
  char curKey[17];        // the frame on screen (its file on the SD card)
  int8_t chosenDash;      // what was picked on the X4 itself (offline), told to the server at the next sync
  int16_t chosenItem;
  uint32_t chosenAt;      // epoch seconds; 0 = nothing picked
  uint32_t lastSync;      // epoch seconds of the last complete sync
  bool grayOnScreen;
  Status status;          // what the status badge in the top corner currently shows
  char lastResult[28];    // outcome of the last sync, for the menu
  bool serverOk;          // the server answered the last request
  bool quickOnScreen;     // a frame is showing in quick black and white (awake); 4 grays come before sleep
  bool reviewPending;     // the Daily Review was finished on the X4; the next sync tells Readwise
  bool lowBattery;        // the low-battery screen is showing
  uint8_t sinceFull;
  uint8_t failures;
  uint8_t wifiChannel;
  uint8_t wifiBssid[6];
  bool onScreenIsDash;  // false when a menu/error screen is showing
  uint32_t nextSyncAt;  // epoch: when to turn WiFi on again (the server says; 0 = at the next wake)
  uint32_t holdS;       // how long a dashboard picked on the X4 stays before the plan takes over
  uint32_t clockSetAt;  // epoch when the server last set the clock
  float clockRate;      // real seconds per second of the X4's sleep clock (measured between syncs)
  uint32_t syncEveryS;  // the time to the next sync when it was set: failed syncs retry sooner, never later
  int16_t pickItem[12];  // per dashboard: the item it was left at on the X4 ...
  uint32_t pickAt[12];   // ... and when (0: not moved since the last sync)
  uint32_t cardMB;       // what inkdash's frames take on the SD card (counted at each sync)
};
static constexpr uint32_t RTC_MAGIC = 0x1D4A5D0E;
// RTC_NOINIT: kept through deep sleep *and* through a restart after a crash (RTC_DATA would be
// reset then, so a crash used to look like a cold start: awake, state lost, a sync every wake).
// After power-on it holds garbage, which the magic number catches.
RTC_NOINIT_ATTR RtcState st;
// Where the X4 was when it last crashed: set at each stage, logged after a crash restart.
RTC_NOINIT_ATTR char crumb[32];
static void at(const char* stage) {
  strncpy(crumb, stage, sizeof crumb - 1);
  crumb[sizeof crumb - 1] = 0;
}

String serverUrl;
String deviceToken;
String orientation = "landscape";  // landscape | landscape_flipped | portrait | portrait_flipped

// ---- small helpers ---------------------------------------------------------
static uint16_t batteryPercent() {
  static BatteryMonitor bat;
  return bat.readPercentage();
}
static uint16_t batteryMv() {
  static BatteryMonitor bat;
  return bat.readMillivolts();
}

static void resetState() {
  memset(&st, 0, sizeof(st));
  st.magic = RTC_MAGIC;
  st.chosenDash = -1;
  st.holdS = 300;
  st.clockRate = 1.0f;
}

// The clock runs on through deep sleep, but on the chip's own RC oscillator, which can be
// off by a percent or more: hours of sleep can leave it minutes out. Each sync measures
// how far it ran off since the last one, and the time and sleep lengths are corrected.
static uint32_t rawEpoch() {
  struct timeval tv;
  gettimeofday(&tv, nullptr);
  return tv.tv_sec > 1600000000 ? static_cast<uint32_t>(tv.tv_sec) : 0;  // 0 until the first sync set the clock
}
static float clockRate() { return st.clockRate > 0.9f && st.clockRate < 1.1f ? st.clockRate : 1.0f; }
static uint32_t nowEpoch() {
  const uint32_t raw = rawEpoch();
  if (!raw || !st.clockSetAt || raw < st.clockSetAt) return raw;
  return st.clockSetAt + static_cast<uint32_t>((raw - st.clockSetAt) * clockRate());
}
static void setClock(uint32_t real) {
  const uint32_t raw = rawEpoch();
  if (raw && st.clockSetAt && raw > st.clockSetAt + 3600) {  // over an hour: enough to measure
    const float measured = float(real - st.clockSetAt) / float(raw - st.clockSetAt);
    if (measured > 0.9f && measured < 1.1f) st.clockRate = st.clockRate > 0.9f ? (st.clockRate + measured) / 2 : measured;
  }
  struct timeval tv = {static_cast<time_t>(real), 0};
  settimeofday(&tv, nullptr);
  st.clockSetAt = real;
}

// ---- the SD card: every frame the X4 can show -----------------------------------
// /inkdash/f/<key>.bin   frames, named by the server's content key (decompressed)
// /inkdash/dash.txt      one line per dashboard: n count current left right refresh
// /inkdash/d<n>.txt      that dashboard's item keys, 17 bytes each ("<16 hex>\n")
// /inkdash/plan.txt      the plan until the next sync (see below)
// /inkdash/hidden.txt    highlights hidden with a side button, until a sync drops them
static constexpr uint8_t MAX_DASH = 12;
static_assert(sizeof(RtcState::pickAt) / sizeof(uint32_t) == MAX_DASH, "one pick per dashboard");
static constexpr const char* SD_ROOT = "/inkdash";
struct DashInfo {
  bool present = false;
  uint16_t count = 0, current = 0;
  char left[10] = "previous", right[10] = "next";  // previous | next | hide | review | -
  bool full = false;  // the dashboard asks for full refreshes (photos)
  char done[17] = "";  // the Daily Review: the screen after its last highlight
  bool sticky = false;  // stays where it's left on the X4 until the plan moves it on
};
static DashInfo dashes[MAX_DASH];

static String framePath(const char* key) { return String(SD_ROOT) + "/f/" + key + ".bin"; }
static String keysPath(uint8_t n) { return String(SD_ROOT) + "/d" + n + ".txt"; }

static void loadPlan();

static bool loadDashInfo() {
  for (auto& d : dashes) d = DashInfo();
  FsFile f = SdMan.open((String(SD_ROOT) + "/dash.txt").c_str(), O_RDONLY);
  if (!f) return false;
  char line[80];
  bool any = false;
  while (f.available()) {
    const int len = f.fgets(line, sizeof line);
    if (len <= 0) break;
    unsigned n, count, current;
    char left[10], right[10], refresh[10];
    if (sscanf(line, "%u %u %u %9s %9s %9s", &n, &count, &current, left, right, refresh) == 6 && n < MAX_DASH) {
      DashInfo& d = dashes[n];
      d.present = count > 0;
      d.count = count;
      d.current = current < count ? current : 0;
      strlcpy(d.left, left, sizeof d.left);
      strlcpy(d.right, right, sizeof d.right);
      d.full = !strcmp(refresh, "full");
      any |= d.present;
    }
  }
  f.close();
  loadPlan();
  return any;
}

// ---- the plan: what to show until the next sync ---------------------------------
// From the server with each sync (/inkdash/plan.txt), followed on timed wakes without WiFi:
//   w epoch n        from then on the day shows dashboard n (-1: leave the screen)
//   c n epoch item   dashboard n's current item from then on (its next highlight, artwork)
//   v n k epoch key  item k of dashboard n is this frame from then on (the weather's hours,
//                    "today" after midnight)
//   e n key          the screen after the last Daily Review highlight
//   s n              dashboard n stays at the item it was left at on the X4 until a c line
//                    moves it on (highlights, art); the others go back to their current item
//   r start end day|span|rotation|dashboards   a part of the day, for the menu's Schedule
struct PlanC { uint32_t t; uint8_t n; uint16_t k; };
struct PlanW { uint32_t t; int8_t n; };
struct PlanV { uint32_t t; uint8_t n; uint16_t k; char key[17]; };
static std::vector<PlanC> planC;
static std::vector<PlanW> planW;
static std::vector<PlanV> planV;
static std::vector<screens::Part> planR;  // the parts of the day, for the menu's Schedule
static std::vector<uint64_t> hiddenKeys;  // sorted
static uint64_t keyValue(const char* k) { return strtoull(k, nullptr, 16); }

static void loadPlan() {
  at("loading the plan");
  planC.clear(), planW.clear(), planV.clear(), planR.clear();
  FsFile f = SdMan.open((String(SD_ROOT) + "/plan.txt").c_str(), O_RDONLY);
  if (f) {
    static char line[320];  // static: off the stack, which a sync already fills
    while (f.available()) {
      if (f.fgets(line, sizeof line) <= 0) break;
      unsigned a, b, c;
      int n;
      char key[20];
      if (line[0] == 'c' && sscanf(line + 2, "%u %u %u", &a, &b, &c) == 3 && a < MAX_DASH)
        planC.push_back({b, (uint8_t)a, (uint16_t)c});
      else if (line[0] == 'w' && sscanf(line + 2, "%u %d", &a, &n) == 2)
        planW.push_back({a, (int8_t)n});
      else if (line[0] == 'v' && sscanf(line + 2, "%u %u %u %19s", &a, &b, &c, key) == 4 && a < MAX_DASH &&
               strlen(key) == 16) {
        PlanV v{c, (uint8_t)a, (uint16_t)b, {}};
        strlcpy(v.key, key, sizeof v.key);
        planV.push_back(v);
      } else if (line[0] == 'e' && sscanf(line + 2, "%u %19s", &a, key) == 2 && a < MAX_DASH && strlen(key) == 16)
        strlcpy(dashes[a].done, key, sizeof dashes[a].done);
      else if (line[0] == 's' && sscanf(line + 2, "%u", &a) == 1 && a < MAX_DASH)
        dashes[a].sticky = true;
      else if (line[0] == 'r' && planR.size() < 24) {
        unsigned za;
        int at = 0;
        if (sscanf(line + 2, "%u %u %n", &a, &za, &at) != 2 || !at) continue;
        line[strcspn(line, "\r\n")] = 0;
        String f4[4];
        const char* q = line + 2 + at;
        for (int i = 0; i < 4 && q; i++) {
          const char* bar = i < 3 ? strchr(q, '|') : nullptr;
          f4[i] = bar ? String(q).substring(0, bar - q) : String(q);
          q = bar ? bar + 1 : nullptr;
        }
        planR.push_back({a, za, f4[0], f4[1], f4[2], f4[3]});
      }
    }
    f.close();
  }
  hiddenKeys.clear();
  FsFile h = SdMan.open((String(SD_ROOT) + "/hidden.txt").c_str(), O_RDONLY);
  if (h) {
    char line[24];
    while (h.available() && h.fgets(line, sizeof line) > 0)
      if (strlen(line) >= 16) hiddenKeys.push_back(keyValue(line));
    h.close();
  }
  std::sort(hiddenKeys.begin(), hiddenKeys.end());
}

static void saveHidden() {
  FsFile h = SdMan.open((String(SD_ROOT) + "/hidden.txt").c_str(), O_WRONLY | O_CREAT | O_TRUNC);
  if (!h) return;
  char k[18];
  for (const uint64_t v : hiddenKeys) {
    snprintf(k, sizeof k, "%016llx\n", (unsigned long long)v);
    h.write(k, 17);
  }
  h.close();
}

static bool isHidden(const char* key) {
  return std::binary_search(hiddenKeys.begin(), hiddenKeys.end(), keyValue(key));
}

// Dashboard n's current item at `now` (the plan, else what the last sync said).
// A dashboard that stays where it's left (s line) shows the item you left it at, until the
// plan moves it on after that.
static int16_t planCurrent(uint8_t n, uint32_t now) {
  if (n >= MAX_DASH) return 0;
  int16_t k = dashes[n].current;
  uint32_t best = 0;
  for (const auto& c : planC)
    if (c.n == n && c.t <= now && c.t >= best) best = c.t, k = c.k;
  if (dashes[n].sticky && st.pickAt[n] && st.pickAt[n] >= best && st.pickAt[n] <= now) k = st.pickItem[n];
  if (k == dashes[n].count && dashes[n].done[0]) return k;  // the review's last screen
  return dashes[n].count ? k % dashes[n].count : k;
}

static bool holdActive(uint32_t now) {
  return st.chosenDash >= 0 && st.chosenAt && now >= st.chosenAt && now - st.chosenAt < st.holdS;
}

static bool itemKey(uint8_t n, uint16_t k, char out[17]);

// The frame for item k of dashboard n at `now`: drawn ahead for later hours when the
// server did so; k == count is the Daily Review's last screen.
static bool itemKeyAt(uint8_t n, uint16_t k, uint32_t now, char out[17]) {
  if (n >= MAX_DASH || !dashes[n].present) return false;
  if (k == dashes[n].count && dashes[n].done[0]) {
    strlcpy(out, dashes[n].done, 17);
    return true;
  }
  if (!itemKey(n, k, out)) return false;
  uint32_t best = 0;
  for (const auto& v : planV)
    if (v.n == n && v.k == k && v.t <= now && v.t >= best) best = v.t, strlcpy(out, v.key, 17);
  return true;
}

// From item k on (dir +1 / -1), the first one not hidden with a side button.
static int16_t skipHidden(uint8_t n, int16_t k, int8_t dir) {
  const DashInfo& d = dashes[n];
  if (!d.count || strcmp(d.left, "hide")) return k;
  char key[17];
  for (uint16_t i = 0; i < d.count; i++) {
    const int16_t c = ((k + dir * (int)i) % d.count + d.count) % d.count;
    if (itemKey(n, c, key) && !isHidden(key)) return c;
  }
  return k;  // all hidden
}

// What should be on screen at `now`: a dashboard picked on the X4 (for the hold time),
// else the day's, else whatever is on screen, each at its current item.
static void planTarget(uint32_t now, uint8_t& dash, int16_t& item) {
  if (holdActive(now) && st.chosenDash < MAX_DASH && dashes[st.chosenDash].present) {
    dash = st.chosenDash, item = st.chosenItem;
    return;
  }
  int8_t w = -1;
  uint32_t best = 0;
  for (const auto& p : planW)
    if (p.t <= now && p.t >= best) best = p.t, w = p.n;
  if (w >= 0 && w < MAX_DASH && dashes[w].present) {
    dash = w;
    item = planCurrent(w, now);
  } else {  // nothing planned: the screen stays as it is
    dash = st.dash, item = st.item;
  }
  if (dash >= MAX_DASH || !dashes[dash].present) {
    dash = 0;
    while (dash < MAX_DASH - 1 && !dashes[dash].present) dash++;
    item = planCurrent(dash, now);
  }
  if (item < 0 || item > dashes[dash].count || (item == dashes[dash].count && !dashes[dash].done[0])) item = 0;
  item = skipHidden(dash, item, 1);
}

// Seconds until the next timed wake: the next change to what's on screen (the day,
// its item, a frame drawn ahead), the end of a hold, or the next sync.
static uint32_t secondsToNextWake() {
  const uint32_t now = nowEpoch();
  if (!now) return DEFAULT_SLEEP_S;  // no clock yet
  uint32_t at = st.nextSyncAt > now ? st.nextSyncAt : now + DEFAULT_SLEEP_S;
  uint8_t dash;
  int16_t item;
  planTarget(now, dash, item);
  if (holdActive(now)) at = min(at, st.chosenAt + st.holdS);
  for (const auto& p : planW)
    if (p.t > now) at = min(at, p.t);
  for (const auto& c : planC)
    if (c.n == dash && c.t > now) at = min(at, c.t);
  for (const auto& v : planV)
    if (v.n == dash && v.k == (uint16_t)item && v.t > now) at = min(at, v.t);
  at += 20;  // just after the change
  return constrain(at - now, MIN_SLEEP_S, MAX_SLEEP_S);
}

// The key of item k of dashboard n (fixed-width lines, so it's one seek).
static bool itemKey(uint8_t n, uint16_t k, char out[17]) {
  if (n >= MAX_DASH || !dashes[n].present || k >= dashes[n].count) return false;
  FsFile f = SdMan.open(keysPath(n).c_str(), O_RDONLY);
  if (!f) return false;
  const bool ok = f.seekSet(static_cast<uint64_t>(k) * 17) && f.read(out, 16) == 16;
  f.close();
  out[16] = 0;
  return ok;
}

static void loadSettings() {
  prefs.begin("inkdash", true);
  serverUrl = prefs.getString("server", "");
  deviceToken = prefs.getString("token", "");
  orientation = prefs.getString("orient", "landscape");
  prefs.end();
  while (serverUrl.endsWith("/")) serverUrl.remove(serverUrl.length() - 1);
}

static void saveSettings(const String& server, const String& token) {
  prefs.begin("inkdash", false);
  prefs.putString("server", server);
  prefs.putString("token", token);
  prefs.end();
}

// ---- orientation -------------------------------------------------------------
static uint8_t gfxRotation() {
  if (orientation == "portrait") return 1;
  if (orientation == "landscape_flipped") return 2;
  if (orientation == "portrait_flipped") return 3;
  return 0;  // landscape: panel native, buttons on the right
}
static bool buttonsOnSide() { return gfxRotation() == 0 || gfxRotation() == 2; }

// Physical front buttons in reading order (slot 1..4) for the current orientation.
static void frontButtons(uint8_t out[SLOTS]) {
  static const uint8_t ltr[SLOTS] = {InputManager::BTN_BACK, InputManager::BTN_CONFIRM, InputManager::BTN_LEFT,
                                     InputManager::BTN_RIGHT};
  const bool reversed = gfxRotation() == 0 || gfxRotation() == 3;
  for (uint8_t i = 0; i < SLOTS; i++) out[i] = ltr[reversed ? SLOTS - 1 - i : i];
}
// Side button that means "previous page" (the one nearer the top / left as held).
static uint8_t prevPageButton() {
  return (gfxRotation() == 2 || gfxRotation() == 3) ? InputManager::BTN_DOWN : InputManager::BTN_UP;
}
static uint8_t nextPageButton() {
  return prevPageButton() == InputManager::BTN_UP ? InputManager::BTN_DOWN : InputManager::BTN_UP;
}

static void setOrientation(const String& o) {
  if (o.isEmpty() || o == orientation) return;
  if (o != "landscape" && o != "landscape_flipped" && o != "portrait" && o != "portrait_flipped") return;
  orientation = o;
  prefs.begin("inkdash", false);
  prefs.putString("orient", o);
  prefs.end();
}

// ---- display ----------------------------------------------------------------
static void refresh(EInkDisplay::RefreshMode mode) {
  display.displayBuffer(mode);
}

static void messageScreen(const char* title, const char* l1, const char* l2 = nullptr, const char* l3 = nullptr,
                          const char* l4 = nullptr) {
  gfx.setRotation(gfxRotation());
  gfx.setTextColor(1);
  gfx.clear();
  gfx.setFont(&FreeSansBold18pt7b);
  gfx.centered(title, buttonsOnSide() ? 100 : 120);
  gfx.setFont(&FreeSans9pt7b);
  int16_t y = buttonsOnSide() ? 170 : 200;
  for (const char* l : {l1, l2, l3, l4}) {
    if (!l) continue;
    gfx.centered(l, y);
    y += 34;
  }
  refresh(EInkDisplay::HALF_REFRESH);
  st.onScreenIsDash = false;
}

static bool readPlane(FsFile& f, uint8_t plane, uint8_t* dst) {
  return f.seekSet(static_cast<uint64_t>(plane) * FRAME_BYTES) && f.read(dst, FRAME_BYTES) == (int)FRAME_BYTES;
}

// ---- status badge ---------------------------------------------------------------
// A small pill in the top-right corner (as held) says whether the X4 is asleep, awake
// or connected. It is drawn into every plane of a frame, and changed on its own with a
// windowed update of just that corner: after a 4-gray frame the driver puts the
// black-and-white baseline back as the panel's reference, so only the badge's pixels
// are driven and the grays elsewhere stay.
static Status liveBadge = Status::Asleep;  // badge for frames drawn by the next fetch

// The corner badge: an icon, never words. Moon: asleep (the timer or a press wakes it).
// Eye: awake, buttons work from the SD card. WiFi: awake and connected. "!": something
// you asked for isn't there (a frame not on the card yet, an empty button); the menu and
// the Device tab say more.
static void drawBadgeInto(Status s) {
  if (s == Status::None) return;
  gfx.setRotation(gfxRotation());
  if (s == Status::Awake && WiFi.status() == WL_CONNECTED) s = Status::Loading;  // shown as WiFi
  const int16_t w = 26, h = 20;
  const int16_t x = gfx.width() - w - 2, y = 1;
  gfx.fillRoundRect(x, y, w, h, 7, 0);  // white
  gfx.drawRoundRect(x, y, w, h, 7, 1);
  const int16_t cx = x + w / 2, cy = y + h / 2;
  switch (s) {
    case Status::Asleep:  // crescent moon
      gfx.fillCircle(cx, cy, 6, 1);
      gfx.fillCircle(cx + 3, cy - 2, 5, 0);
      break;
    case Status::Awake:  // open eye
      gfx.drawCircle(cx, cy, 6, 1);
      gfx.fillCircle(cx, cy, 2, 1);
      break;
    case Status::Loading: {  // WiFi: a dot and two arcs
      const int16_t by = cy + 5;
      gfx.fillCircle(cx, by - 1, 1, 1);
      for (int r : {5, 6, 9, 10})
        for (int deg = -135; deg <= -45; deg += 4) {
          const float a = deg * 0.0174533f;
          gfx.drawPixel(cx + lroundf(r * cosf(a)), by + lroundf(r * sinf(a)), 1);
        }
      break;
    }
    case Status::Offline:  // "!"
      gfx.fillRect(cx - 1, cy - 6, 3, 8, 1);
      gfx.fillRect(cx - 1, cy + 4, 3, 3, 1);
      break;
    default:
      break;
  }
}

// ---- side-button icons ----------------------------------------------------------
// While the X4 is awake, small icons by its side buttons say what they do on this
// dashboard (previous / next, hide this highlight, the Daily Review). They are drawn here,
// not into the frames, so asleep the screen is just the dashboard. Where they sit as held:
// the top edge (landscape), the bottom (flipped), the right or left edge (portrait); the
// "left" button is the one nearer the top or left.
static bool sideLive = false;      // awake: icons wanted
static bool sideOnScreen = false;  // icons are on the panel now
static constexpr int16_t SIDE_R = 13, SIDE_GAP = 40;

static bool sideSpots(int16_t cx[2], int16_t cy[2]) {
  if (st.dash >= MAX_DASH || !dashes[st.dash].present) return false;
  const DashInfo& d = dashes[st.dash];
  if (!strcmp(d.left, "-") && !strcmp(d.right, "-")) return false;
  gfx.setRotation(gfxRotation());
  const int16_t W = gfx.width(), H = gfx.height();
  if (orientation.startsWith("portrait")) {
    const int16_t x = orientation == "portrait" ? W - SIDE_R - 2 : SIDE_R + 1;
    cx[0] = cx[1] = x, cy[0] = H / 2 - SIDE_GAP, cy[1] = H / 2 + SIDE_GAP;
  } else {
    const int16_t y = orientation == "landscape" ? SIDE_R + 1 : H - SIDE_R - 2;
    cy[0] = cy[1] = y, cx[0] = W / 2 - SIDE_GAP, cx[1] = W / 2 + SIDE_GAP;
  }
  return true;
}

// The logical rectangle the icons take (for a windowed update).
static bool sideRect(int16_t& x, int16_t& y, int16_t& w, int16_t& h) {
  int16_t cx[2], cy[2];
  if (!sideSpots(cx, cy)) return false;
  x = min(cx[0], cx[1]) - SIDE_R - 1, y = min(cy[0], cy[1]) - SIDE_R - 1;
  w = abs(cx[1] - cx[0]) + 2 * SIDE_R + 3, h = abs(cy[1] - cy[0]) + 2 * SIDE_R + 3;
  return true;
}

static void thickLine(int16_t x0, int16_t y0, int16_t x1, int16_t y1, bool vertical, uint16_t c) {
  for (int8_t o = -1; o <= 1; o++)
    vertical ? gfx.drawLine(x0, y0 + o, x1, y1 + o, c) : gfx.drawLine(x0 + o, y0, x1 + o, y1, c);
}

static void drawSideInto() {
  int16_t cx[2], cy[2];
  if (!sideLive || !sideSpots(cx, cy)) return;
  const bool portrait = orientation.startsWith("portrait");
  const DashInfo& d = dashes[st.dash];
  for (uint8_t i = 0; i < 2; i++) {
    const char* a = i ? d.right : d.left;
    const int16_t x = cx[i], y = cy[i];
    if (!strcmp(a, "-") || !a[0]) continue;
    gfx.fillCircle(x, y, SIDE_R, 0);  // white
    if (!strcmp(a, "hide")) {  // an eye, struck through
      for (int16_t dx = -8; dx <= 8; dx++) {
        const int16_t dy = lroundf(5.0f * (1.0f - (dx * dx) / 64.0f));
        for (int16_t t = 0; t < 2; t++) {
          gfx.drawPixel(x + dx, y - dy - t + 1, 1);
          gfx.drawPixel(x + dx, y + dy + t - 1, 1);
        }
      }
      gfx.fillCircle(x, y, 2, 1);
      for (int8_t o = -2; o <= 2; o++) gfx.drawLine(x - 8 + o, y + 8, x + 8 + o, y - 8, o == -2 || o == 2 ? 0 : 1);
      continue;
    }
    if (!strcmp(a, "random")) {  // a die
      gfx.drawRoundRect(x - 8, y - 8, 17, 17, 4, 1);
      gfx.drawRoundRect(x - 7, y - 7, 15, 15, 3, 1);
      for (const int8_t d : {-4, 0, 4}) gfx.fillCircle(x + d, y + d, 1, 1);
      gfx.fillCircle(x - 4, y + 4, 1, 1);
      gfx.fillCircle(x + 4, y - 4, 1, 1);
      continue;
    }
    // a chevron: back for "previous", on for "next" and the review
    const int8_t s = !strcmp(a, "previous") ? -1 : 1;
    if (portrait) {  // up / down
      thickLine(x - 6, y - 3 * s, x, y + 3 * s, true, 1);
      thickLine(x, y + 3 * s, x + 6, y - 3 * s, true, 1);
    } else {  // left / right
      thickLine(x - 3 * s, y - 6, x + 3 * s, y, false, 1);
      thickLine(x + 3 * s, y, x - 3 * s, y + 6, false, 1);
    }
  }
}

static void drawOverlays(Status badge) {
  drawBadgeInto(badge);
  drawSideInto();
}

// Shows a frame from the SD card with a status badge. 1-bit frames are one plane;
// 4-gray frames carry a B/W plane plus the absolute LSB/MSB planes (black 00, dark 01,
// light 10, white 11), pushed through the framebuffer one plane at a time so no extra
// RAM is needed, then a dithered 1-bit plane for quick browsing. The badge is white
// pixels with black ink, the same bit pattern in every plane.
// Quick mode (button presses): a 4-gray frame is shown as its dithered 1-bit plane with
// a fast refresh, and turns 4-gray once the buttons rest.
static bool showFrame(const char* key, EInkDisplay::RefreshMode mode, Status badge, bool quick = false) {
  if (!key || !key[0]) return false;
  FsFile f = SdMan.open(framePath(key).c_str(), O_RDONLY);
  if (!f) return false;
  const size_t size = f.fileSize();
  uint8_t* fb = display.getFrameBuffer();
  if (size != FRAME_BYTES && size != GRAY_FRAME_BYTES && size != QUICK_FRAME_BYTES) {
    f.close();
    return false;
  }
  if (key != st.curKey) strlcpy(st.curKey, key, sizeof st.curKey);
  if (quick && size >= GRAY_FRAME_BYTES) {
    const bool ok = readPlane(f, size == QUICK_FRAME_BYTES ? 3 : 0, fb);
    f.close();
    if (!ok) return false;
    drawOverlays(badge);
    refresh(EInkDisplay::FAST_REFRESH);
    st.onScreenIsDash = true;
    st.grayOnScreen = false;
    st.quickOnScreen = true;
    sideOnScreen = sideLive;
    st.status = badge;
    return true;
  }
  st.quickOnScreen = false;
  if (!readPlane(f, 0, fb)) {
    f.close();
    return false;
  }
  drawOverlays(badge);
  bool shown = false;
  if (size >= GRAY_FRAME_BYTES && display.grayscaleCapabilities(freeink::GrayscaleMode::Absolute).supported() &&
      display.displayGrayscaleBase(freeink::GrayscaleMode::Absolute)) {
    // SSD1677 shows nothing yet (one combined activation); UC8179 conditions with the B/W base.
    if (readPlane(f, 1, fb)) {
      drawOverlays(badge);
      display.copyGrayscaleLsbBuffers(fb);
      if (readPlane(f, 2, fb)) {
        drawOverlays(badge);
        display.copyGrayscaleMsbBuffers(fb);
        display.displayGrayBuffer();
        shown = true;
      }
    }
    // Restore the B/W baseline in controller RAM and the framebuffer (also cancels
    // an incomplete pass), so the next ordinary refresh starts from a known image.
    readPlane(f, 0, fb);
    drawOverlays(badge);
    display.cleanupGrayscaleBuffers(shown ? fb : nullptr);
  }
  f.close();
  if (!shown) refresh(mode);  // 1-bit frame, or the panel can't do 4 grays: show the B/W plane
  st.onScreenIsDash = true;
  st.grayOnScreen = shown;
  sideOnScreen = sideLive;
  st.status = badge;
  return true;
}

static bool showFrame(const char* key, EInkDisplay::RefreshMode mode) { return showFrame(key, mode, liveBadge); }

// Item k of dashboard n, from the SD card.
static bool showItem(uint8_t n, int16_t k, EInkDisplay::RefreshMode mode, Status badge, bool quick) {
  char key[17];
  if (!itemKeyAt(n, k, nowEpoch(), key)) return false;
  // before drawing: the side-button icons are drawn for st.dash (set afterwards, they were
  // the previous dashboard's)
  const uint8_t dash = st.dash;
  const int16_t item = st.item;
  st.dash = n;
  st.item = k;
  if (showFrame(key, mode, badge, quick)) return true;
  st.dash = dash;
  st.item = item;
  return false;
}

static constexpr int16_t STATUS_W = 40, STATUS_H = 24;  // the badge's corner

static void physicalRect(int16_t lx, int16_t ly, int16_t lw, int16_t lh, uint16_t& x, uint16_t& y, uint16_t& w,
                         uint16_t& h) {
  int16_t xs[2] = {lx, static_cast<int16_t>(lx + lw - 1)}, ys[2] = {ly, static_cast<int16_t>(ly + lh - 1)};
  int16_t minx = 799, miny = 479, maxx = 0, maxy = 0;
  for (int16_t cx : xs)
    for (int16_t cy : ys) {
      int16_t px, py;
      switch (gfxRotation()) {
        case 1: px = cy; py = 479 - cx; break;
        case 2: px = 799 - cx; py = 479 - cy; break;
        case 3: px = 799 - cy; py = cx; break;
        default: px = cx; py = cy; break;
      }
      minx = min(minx, px), maxx = max(maxx, px), miny = min(miny, py), maxy = max(maxy, py);
    }
  minx &= ~7;  // windows start on a byte boundary
  maxx = min<int16_t>(799, maxx | 7);
  x = minx, y = miny, w = maxx - minx + 1, h = maxy - miny + 1;
}

// Changes the badge, and puts the side-button icons on or takes them off, on the dashboard
// that is on screen: just those windows of the panel are updated.
static void drawStatus(Status s) {
  if (s == Status::Awake && WiFi.status() == WL_CONNECTED) s = Status::Loading;  // the WiFi icon
  liveBadge = s;
  if (!st.onScreenIsDash) return;
  const bool badge = s != st.status;
  int16_t sx, sy, sw, sh;
  const bool side = sideLive != sideOnScreen && sideRect(sx, sy, sw, sh);
  if (!badge && !side) return;
  // the frame from the card, with the badge and the icons (if awake) drawn on it
  gfx.setRotation(gfxRotation());
  const int16_t lx = gfx.width() - STATUS_W;
  FsFile f = SdMan.open(framePath(st.curKey).c_str(), O_RDONLY);
  const uint8_t plane = st.quickOnScreen && f && f.fileSize() == QUICK_FRAME_BYTES ? 3 : 0;
  if (!f || !readPlane(f, plane, display.getFrameBuffer())) {
    if (f) f.close();
    return;
  }
  f.close();
  drawOverlays(s);
  uint16_t x, y, w, h;
  if (badge) {
    physicalRect(lx, 0, STATUS_W, STATUS_H, x, y, w, h);
    display.displayWindow(x, y, w, h);
  }
  if (side) {
    physicalRect(sx, sy, sw, sh, x, y, w, h);
    display.displayWindow(x, y, w, h);
  }
  sideOnScreen = sideLive;
  st.status = s;
}

// Whether the frame on screen is only black and white where the icons are, so taking
// them off in a black-and-white window gives back exactly what was there.
static bool sideAreaFlat() {
  int16_t sx, sy, sw, sh;
  if (!st.grayOnScreen || !sideRect(sx, sy, sw, sh)) return true;
  uint16_t x, y, w, h;
  physicalRect(sx, sy, sw, sh, x, y, w, h);
  FsFile f = SdMan.open(framePath(st.curKey).c_str(), O_RDONLY);
  if (!f || f.fileSize() < GRAY_FRAME_BYTES) {
    if (f) f.close();
    return true;
  }
  uint8_t a[100], b[100];
  const uint16_t n = w / 8;
  bool flat = true;
  for (uint16_t r = y; r < y + h && flat; r++) {  // gray pixels are where LSB and MSB differ
    const uint32_t off = (uint32_t)r * 100 + x / 8;
    if (!f.seekSet(FRAME_BYTES + off) || f.read(a, n) != n || !f.seekSet(2 * FRAME_BYTES + off) ||
        f.read(b, n) != n) {
      flat = false;
      break;
    }
    flat = !memcmp(a, b, n);
  }
  f.close();
  return flat;
}

// ---- QR codes ----------------------------------------------------------------------
static int16_t qrX, qrY, qrModule;
static void qrDraw(esp_qrcode_handle_t q) {
  const int n = esp_qrcode_get_size(q);
  gfx.fillRect(qrX - 2 * qrModule, qrY - 2 * qrModule, (n + 4) * qrModule, (n + 4) * qrModule, 0);  // quiet zone
  for (int yy = 0; yy < n; yy++)
    for (int xx = 0; xx < n; xx++)
      if (esp_qrcode_get_module(q, xx, yy)) gfx.fillRect(qrX + xx * qrModule, qrY + yy * qrModule, qrModule, qrModule, 1);
}
// Draws a QR code whose top-left is (x, y), about `size` px wide.
static void drawQr(const String& text, int16_t x, int16_t y, int16_t size) {
  esp_qrcode_config_t cfg = ESP_QRCODE_CONFIG_DEFAULT();
  cfg.display_func = qrDraw;
  cfg.max_qrcode_version = 8;
  cfg.qrcode_ecc_level = ESP_QRCODE_ECC_LOW;
  qrX = x, qrY = y;
  // module size depends on the version the text needs; estimate from its length
  const int modules = text.length() <= 25 ? 25 : text.length() <= 47 ? 29 : text.length() <= 77 ? 33 : 41;
  qrModule = max<int16_t>(2, size / modules);
  esp_qrcode_generate(&cfg, text.c_str());
}

// ---- networking ----------------------------------------------------------------
// WiFi.SSID() only reports the network while connected; the credentials saved by
// the setup portal are read from the WiFi driver's NVS config instead.
static String storedSsid() {
  WiFi.mode(WIFI_STA);
  wifi_config_t conf;
  if (esp_wifi_get_config(WIFI_IF_STA, &conf) != ESP_OK) return String();
  return String(reinterpret_cast<const char*>(conf.sta.ssid));
}

// ---- stopping with POWER ----------------------------------------------------------
// A sync spends most of its time waiting for the network, where polling the buttons misses
// a short press: while one runs, POWER is an interrupt that raises a flag, looked at
// wherever the sync waits.
static volatile bool stopAsked = false;
static bool stopArmed = false;
static void IRAM_ATTR onStopPress() { stopAsked = true; }
static void armStop() {
  if (stopArmed) return;
  freeink::PowerManager::waitForPowerButtonRelease();  // still held from closing the menu: not a stop
  stopAsked = false;
  stopArmed = true;
  attachInterrupt(digitalPinToInterrupt(InputManager::POWER_BUTTON_PIN), onStopPress,
                  BoardConfig::ACTIVE.input.powerActiveHigh ? RISING : FALLING);
}
static void disarmStop() {
  if (!stopArmed) return;
  detachInterrupt(digitalPinToInterrupt(InputManager::POWER_BUTTON_PIN));
  stopArmed = false;
}
static bool stopping() { return stopArmed && stopAsked; }

static bool wifiConnect(bool blocking) {
  if (WiFi.status() == WL_CONNECTED) return true;
  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  const String ssid = storedSsid();
  const String psk = WiFi.psk();
  if (ssid.length() && st.wifiChannel) {
    WiFi.begin(ssid.c_str(), psk.c_str(), st.wifiChannel, st.wifiBssid);  // fast path: skip the scan
  } else {
    WiFi.begin();
  }
  if (!blocking) return false;
  const uint32_t start = millis();
  while (WiFi.status() != WL_CONNECTED && !stopping() && millis() - start < WIFI_TIMEOUT_MS) delay(50);
  if (WiFi.status() != WL_CONNECTED && !stopping() && st.wifiChannel) {
    // Router moved channel or AP changed: forget the hint and do a normal scan.
    st.wifiChannel = 0;
    WiFi.disconnect();
    WiFi.begin();
    const uint32_t s2 = millis();
    while (WiFi.status() != WL_CONNECTED && !stopping() && millis() - s2 < WIFI_TIMEOUT_MS) delay(50);
  }
  return WiFi.status() == WL_CONNECTED;
}

static void rememberWifi() {
  if (WiFi.status() != WL_CONNECTED) return;
  st.wifiChannel = WiFi.channel();
  memcpy(st.wifiBssid, WiFi.BSSID(), 6);
}

static bool hasStoredWifi() { return storedSsid().length() > 0; }

static WiFiClient* makeClient() {
  if (serverUrl.startsWith("https://")) {
    auto* c = new WiFiClientSecure();
    // The server is your own, reached on your LAN or through SWAG. Certificate
    // pinning would break on every Let's Encrypt renewal, so TLS here gives
    // encryption without identity checks. Prefer the plain LAN URL.
    c->setInsecure();
    return c;
  }
  return new WiFiClient();
}


static void appendLog(const String& line);
static String kvGet(const String& body, const char* key);

// Draws the progress screen: a clean refresh when it first comes up or `fresh`, else a fast one.
static bool progressUp = false;
static void drawProgress(const screens::Progress& p, bool fresh = false) {
  gfx.setRotation(gfxRotation());
  gfx.clear();
  screens::progress(gfx, p, batteryPercent());
  refresh(fresh || !progressUp ? EInkDisplay::HALF_REFRESH : EInkDisplay::FAST_REFRESH);
  progressUp = true;
  st.onScreenIsDash = false;
}

static screens::Progress updateView;
static uint32_t updateDrawnAt = 0;

// Installs the firmware the server offers, if it's another one. Then the X4 restarts and
// syncs (`watched`: someone started this, so with the progress screen, and awake afterwards).
static void maybeUpdateFirmware(const String& advertised, bool watched, bool manual = false) {
  if (advertised.isEmpty() || advertised == FW_VERSION) return;
  if (!manual && batteryPercent() < 30) return;
  // Each advertised version gets three tries on its own (a dropped download is retried at
  // the next sync), so a broken image can't cause a boot loop; the menu can always try again.
  prefs.begin("inkdash", false);
  const String tried = prefs.getString("ota_tried", "");
  const uint8_t tries = tried == advertised ? prefs.getUChar("ota_tries", 0) : 0;
  if (tries >= 3 && !manual) {
    prefs.end();
    return;
  }
  prefs.putString("ota_tried", advertised);
  prefs.putUChar("ota_tries", tries + 1);
  prefs.end();
  disarmStop();  // writing the firmware isn't interrupted
  updateView = screens::Progress();
  updateView.title = "Firmware update";
  updateView.steps[0] = "Download", updateView.steps[1] = "Restart", updateView.steps[2] = "Sync";
  updateView.head = String(FW_VERSION) + "  to  " + advertised;
  updateView.detail = "Starting the download";
  updateView.foot = "Keep the X4 on. It restarts by itself, then syncs.";
  drawProgress(updateView, true);
  updateDrawnAt = millis();
  std::unique_ptr<WiFiClient> client(makeClient());
  HTTPUpdate update(30000);  // patient: through a reverse proxy the first bytes can take a while
  update.rebootOnUpdate(false);
  update.onProgress([](int done, int total) {
    if (total <= 0 || done >= total || millis() - updateDrawnAt < 3000) return;
    updateView.detail = "";
    updateView.done = done, updateView.total = total;
    updateView.left = String(done / 1024) + " of " + String(total / 1024) + " KB";
    updateView.right = String((int)(100LL * done / total)) + "%";
    drawProgress(updateView);
    updateDrawnAt = millis();
  });
  const auto r = update.update(*client, serverUrl + "/api/device/firmware?token=" + deviceToken);
  if (r == HTTP_UPDATE_OK) {
    appendLog("firmware " + advertised + " installed: restarting");
    prefs.begin("inkdash", false);
    prefs.putUChar("ota_sync", watched ? 2 : 1);  // the new firmware syncs first thing
    prefs.end();
    updateView.step = 1;
    updateView.detail = "Restarting";
    updateView.total = 0;
    drawProgress(updateView);
    ESP.restart();
  }
  const String why = update.getLastErrorString();
  appendLog("firmware " + advertised + " failed (try " + String(tries + 1) + " of 3): " + why);
  messageScreen("Update failed", why.c_str(), "The X4 carries on with " FW_VERSION ".");
  progressUp = false;
  delay(3000);
}

static constexpr uint8_t LOW_BATTERY_SYNC = 8;  // below this a sync stops downloading

// ---- syncing ---------------------------------------------------------------------
// On a timed wake (or "Sync now" in the menu) the X4 asks the server for its manifest
// (every dashboard it can show, each item's key, what to show now), downloads the
// frames it doesn't have yet, and drops the ones nothing refers to any more. Manual
// wakes then work from the SD card alone, without WiFi.
enum class SyncResult { Ok, NoServer, Rejected, Partial, Building, Cancelled };
static uint32_t buildingDone = 0, buildingTotal = 0;  // the frames the server has drawn, while it prepares them

// Streams a zlib body into a file, inflating with the ROM's tinfl. Returns the bytes written.
static size_t inflateTo(WiFiClient* in, int inLen, FsFile& out) {
  auto* r = static_cast<tinfl_decompressor*>(malloc(sizeof(tinfl_decompressor)));
  auto* dict = static_cast<uint8_t*>(malloc(TINFL_LZ_DICT_SIZE));
  static uint8_t buf[2048];
  size_t written = 0;
  if (r && dict) {
    tinfl_init(r);
    size_t avail = 0, pos = 0, dictOfs = 0;
    int readTotal = 0;
    uint32_t last = millis();
    for (;;) {
      if (avail == 0 && (inLen < 0 || readTotal < inLen)) {
        const int a = in->available();
        if (a <= 0) {
          if (stopping() || !in->connected() || millis() - last > 10000) break;
          delay(2);
          continue;
        }
        size_t want = min<size_t>(a, sizeof buf);
        if (inLen >= 0) want = min<size_t>(want, inLen - readTotal);
        avail = in->readBytes(buf, want);
        pos = 0;
        readTotal += avail;
        last = millis();
      }
      size_t inBytes = avail, outBytes = TINFL_LZ_DICT_SIZE - dictOfs;
      const bool more = inLen < 0 || readTotal < inLen;
      const tinfl_status s = tinfl_decompress(r, buf + pos, &inBytes, dict, dict + dictOfs, &outBytes,
                                              TINFL_FLAG_PARSE_ZLIB_HEADER | (more ? TINFL_FLAG_HAS_MORE_INPUT : 0));
      pos += inBytes;
      avail -= inBytes;
      if (outBytes) {
        if (out.write(dict + dictOfs, outBytes) != outBytes) break;
        written += outBytes;
        dictOfs = (dictOfs + outBytes) & (TINFL_LZ_DICT_SIZE - 1);
      }
      if (s == TINFL_STATUS_DONE || s < 0) {
        if (s < 0) written = 0;
        break;
      }
      if (s == TINFL_STATUS_NEEDS_MORE_INPUT && avail == 0 && !more) {
        written = 0;  // cut short
        break;
      }
    }
  }
  free(dict);
  free(r);
  return written;
}

static bool downloadFrame(HTTPClient& http, WiFiClient& client, const char* key) {
  const String url = serverUrl + "/api/device/item/" + key;
  if (!http.begin(client, url)) return false;
  http.addHeader("Authorization", "Bearer " + deviceToken);
  const int code = http.GET();
  bool ok = false;
  if (code == 200) {
    const String tmp = framePath(key) + ".tmp";
    FsFile f = SdMan.open(tmp.c_str(), O_WRONLY | O_CREAT | O_TRUNC);
    if (f) {
      const size_t n = inflateTo(http.getStreamPtr(), http.getSize(), f);
      f.close();
      ok = n == FRAME_BYTES || n == GRAY_FRAME_BYTES || n == QUICK_FRAME_BYTES;
      if (ok) {
        SdMan.remove(framePath(key).c_str());
        ok = SdMan.rename(tmp.c_str(), framePath(key).c_str());
      } else {
        SdMan.remove(tmp.c_str());
      }
    }
  }
  http.end();
  return ok;
}

// ---- wake log ----------------------------------------------------------------------
// One line per sync or timed wake ("<epoch> timer: ok, wifi 1.2 s, ...") in the internal
// flash (LittleFS, wear-levelled; it also works with no SD card), sent with each sync so
// the web UI can show what the X4 has been doing. Kept under LOG_MAX.
static constexpr const char* LOG_PATH = "/log.txt";
static uint32_t syncDownloaded = 0, syncFailed = 0, syncManifestMs = 0;
static bool logReady = false;

static constexpr size_t LOG_MAX = 16000, LOG_KEEP = 10000;  // a day and a half of wakes

static void appendLog(const String& line) {
  if (!logReady) return;
  size_t size;
  {
    File f = LittleFS.open(LOG_PATH, "a");
    if (!f) return;
    f.print(String(nowEpoch()) + " " + line + "\n");
    size = f.size();
  }
  if (size < LOG_MAX) return;
  // the last LOG_KEEP bytes, from a whole line on, into a new file that takes its place
  static const char* const NEXT = "/log.new";
  {
    File f = LittleFS.open(LOG_PATH, "r");
    File w = LittleFS.open(NEXT, "w");
    if (!f || !w) return;
    f.seek(size - LOG_KEEP);
    static uint8_t buf[512];
    bool started = false;
    int n;
    while ((n = f.read(buf, sizeof buf)) > 0) {
      int from = 0;
      if (!started) {
        while (from < n && buf[from] != '\n') from++;
        if (from == n) continue;
        from++;
        started = true;
      }
      w.write(buf + from, n - from);
    }
  }
  LittleFS.remove(LOG_PATH);
  LittleFS.rename(NEXT, LOG_PATH);
}

// "battery 80%, 3912 mV, awake 4.1 s": the percentage only moves in steps of 10, the
// voltage and the time awake show what a wake costs.
static String powerNote() {
  return String("battery ") + batteryPercent() + "%, " + batteryMv() + " mV, awake " + String(millis() / 1000.0, 1) + " s";
}

static void uploadLog(HTTPClient& http, WiFiClient& client) {
  if (!logReady) return;
  File f = LittleFS.open(LOG_PATH, "r");
  if (!f || !f.size() || !http.begin(client, serverUrl + "/api/device/log")) return;
  http.addHeader("Authorization", "Bearer " + deviceToken);
  http.addHeader("Content-Type", "text/plain");
  http.sendRequest("POST", &f, f.size());  // straight from the flash, not through the heap
  http.end();
}

// One pass over the frame folder: the keys present (sorted), deleting leftovers of
// interrupted downloads. Looking each key up separately would rescan the FAT directory
// every time, which with a thousand frames keeps the card busy for many seconds.
static std::vector<uint64_t> framesOnCard() {
  std::vector<uint64_t> have;
  FsFile dir = SdMan.open((String(SD_ROOT) + "/f").c_str(), O_RDONLY);
  if (!dir) return have;
  FsFile f;
  char name[40];
  std::vector<String> junk;
  while (f.openNext(&dir, O_RDONLY)) {
    const size_t len = f.getName(name, sizeof name);
    f.close();
    if (len == 20 && !strcmp(name + 16, ".bin")) {
      name[16] = 0;
      have.push_back(keyValue(name));
    } else if (len > 4 && !strcmp(name + len - 4, ".tmp")) {
      junk.push_back(String(SD_ROOT) + "/f/" + name);
    }
  }
  dir.close();
  for (const String& j : junk) SdMan.remove(j.c_str());
  std::sort(have.begin(), have.end());
  return have;
}

static void keyName(uint64_t v, char* out) { snprintf(out, 17, "%016llx", (unsigned long long)v); }

static screens::Progress syncView(uint8_t step, const char* head, const String& detail = String()) {
  screens::Progress p;
  p.title = "Syncing";
  p.steps[0] = "WiFi", p.steps[1] = "Server", p.steps[2] = "Frames";
  p.step = step;
  p.head = head;
  p.detail = detail;
  p.foot = "POWER stops. What's already here is kept.";
  return p;
}

// The whole sync. `progress`: show a progress screen when there is a lot to download.
static SyncResult syncNow(bool progress) {
  if (serverUrl.isEmpty() || WiFi.status() != WL_CONNECTED) return SyncResult::NoServer;
  SdMan.mkdir((String(SD_ROOT) + "/f").c_str());
  // The client must outlive http: HTTPClient keeps a pointer to it for a kept-alive
  // connection and stops it when it is destroyed. Deleting the client first (as up to
  // 1.13.0) made that a use-after-free: the crash at the end of every sync.
  std::unique_ptr<WiFiClient> client(makeClient());
  HTTPClient http;
  http.setReuse(true);  // one connection for the manifest and all frames
  http.setTimeout(30000);
  syncDownloaded = syncFailed = 0;
  at("sync: listing the card");
  const std::vector<uint64_t> have = framesOnCard();
  String url = serverUrl + "/api/device/manifest?bat=" + batteryPercent() + "&mv=" + batteryMv() +
               "&rssi=" + WiFi.RSSI() + "&fw=" FW_VERSION + "&sd=" +
               String((uint32_t)((uint64_t)have.size() * QUICK_FRAME_BYTES >> 20)) + "/" +
               String((uint32_t)(SdMan.sdTotalBytes() >> 20));
  const uint32_t now = nowEpoch();
  if (st.chosenDash >= 0 && st.chosenAt && now >= st.chosenAt)
    url += String("&chosen=") + st.chosenDash + "&item=" + st.chosenItem + "&ago=" + (now - st.chosenAt);
  if (!hiddenKeys.empty()) {  // highlights hidden with a side button: never shown again
    url += "&hidden=";
    char k[18];
    for (size_t i = 0; i < hiddenKeys.size() && i < 60; i++) {
      snprintf(k, sizeof k, "%s%016llx", i ? "," : "", (unsigned long long)hiddenKeys[i]);
      url += k;
    }
  }
  const bool reviewSent = st.reviewPending;
  if (reviewSent) url += "&review_done=1";
  {  // where each dashboard was left: the server carries on from there
    bool first = true;
    char key[17];
    for (uint8_t n = 0; n < MAX_DASH; n++) {
      if (!st.pickAt[n] || st.pickAt[n] > now || !itemKeyAt(n, st.pickItem[n], now, key)) continue;
      url += (first ? "&picks=" : ",") + String(n) + ":" + key + ":" + (now - st.pickAt[n]);
      first = false;
    }
  }
  if (!http.begin(*client, url)) {
    return SyncResult::NoServer;
  }
  http.addHeader("Authorization", "Bearer " + deviceToken);
  const uint32_t askedAt = millis();
  const int code = http.GET();
  syncManifestMs = millis() - askedAt;
  st.serverOk = code == 200 || code == 503;
  if (code == 503) {
    // The server is still drawing the frames (a first sync can be hundreds): "building=12/530"
    const String body = http.getString();
    unsigned a = 0, b = 0;
    const int at = body.indexOf("building=");
    if (at < 0 || sscanf(body.c_str() + at + 9, "%u/%u", &a, &b) != 2) a = b = 0;
    buildingDone = a, buildingTotal = b;
    strlcpy(st.lastResult, "server still preparing", sizeof st.lastResult);
    http.end();
    client->stop();
    maybeUpdateFirmware(kvGet(body, "firmware"), progress);  // no need to wait for the frames first
    return SyncResult::Building;
  }
  if (code != 200) {
    if (code < 0) strlcpy(st.lastResult, "server unreachable", sizeof st.lastResult);
    else snprintf(st.lastResult, sizeof st.lastResult, "HTTP %d", code);
    http.end();
    return code == 401 || code == 403 ? SyncResult::Rejected : SyncResult::NoServer;
  }

  if (reviewSent) st.reviewPending = false;  // the server has it

  // The manifest goes straight to the card: it can list thousands of items.
  const String mpath = String(SD_ROOT) + "/manifest.new";
  {
    FsFile m = SdMan.open(mpath.c_str(), O_WRONLY | O_CREAT | O_TRUNC);
    WiFiClient* s = http.getStreamPtr();
    static uint8_t buf[1024];
    int left = http.getSize();
    uint32_t last = millis();
    while (m && !stopping() && (left < 0 || left > 0) && millis() - last < 10000) {
      const int a = s->available();
      if (a <= 0) {
        if (!s->connected()) break;
        delay(2);
        continue;
      }
      const int n = s->readBytes(buf, min<int>(a, sizeof buf));
      m.write(buf, n);
      if (left > 0) left -= n;
      last = millis();
    }
    m.close();
  }
  http.end();
  // Stopped with POWER: the dashboards on the card stay as they are (frames already
  // downloaded are kept for next time), and a timed sync finishes the job in half an hour.
  auto stopped = [&]() {
    client->stop();
    strlcpy(st.lastResult, "stopped", sizeof st.lastResult);
    const uint32_t t = nowEpoch();
    if (t) st.nextSyncAt = t + 1800;
    return SyncResult::Cancelled;
  };
  if (stopping()) return stopped();

  // Read it: settings, what to show, the dashboards and their keys (written next to the
  // current files as .new, swapped in at the end), and the keys still missing.
  std::vector<uint64_t> keep, missing;
  String firmware;
  unsigned dashLines = 0;
  {
    FsFile m = SdMan.open(mpath.c_str(), O_RDONLY);
    FsFile dashOut = SdMan.open((String(SD_ROOT) + "/dash.new").c_str(), O_WRONLY | O_CREAT | O_TRUNC);
    FsFile keysOut;
    at("sync: reading the manifest");
    FsFile planOut = SdMan.open((String(SD_ROOT) + "/plan.new").c_str(), O_WRONLY | O_CREAT | O_TRUNC);
    int curDash = -1;
    static char line[320];
    while (m && m.available()) {
      int len = m.fgets(line, sizeof line);
      if (len <= 0) break;
      while (len > 0 && (line[len - 1] == '\n' || line[len - 1] == '\r')) line[--len] = 0;
      if (line[0] == 'i' && line[1] == ' ') {
        unsigned n, k;
        char key[20];
        if (sscanf(line + 2, "%u %u %19s", &n, &k, key) != 3 || strlen(key) != 16) continue;
        if ((int)n != curDash) {
          if (keysOut) keysOut.close();
          curDash = n;
          keysOut = SdMan.open((keysPath(n) + ".new").c_str(), O_WRONLY | O_CREAT | O_TRUNC);
        }
        if (keysOut) {
          keysOut.write(key, 16);
          keysOut.write('\n');
        }
        const uint64_t v = keyValue(key);
        keep.push_back(v);
        if (!std::binary_search(have.begin(), have.end(), v)) missing.push_back(v);
      } else if (line[0] == 'd' && line[1] == ' ') {
        unsigned n, count, current;
        char left[12], right[12], refresh[12];
        if (sscanf(line + 2, "%u %u %u %11s %11s %11s", &n, &count, &current, left, right, refresh) == 6 && dashOut) {
          char out[80];
          snprintf(out, sizeof out, "%u %u %u %s %s %s\n", n, count, current, left, right, refresh);
          dashOut.write(out, strlen(out));
          dashLines++;
        }
      } else if ((line[0] == 'c' || line[0] == 'w' || line[0] == 'v' || line[0] == 'e' || line[0] == 's' ||
                  line[0] == 'r') &&
                 line[1] == ' ') {
        if (planOut) {
          planOut.write(line, len);
          planOut.write('\n');
        }
        // frames drawn ahead and the review's last screen are downloaded like items
        const char* key = line[0] == 'v' || line[0] == 'e' ? strrchr(line, ' ') : nullptr;
        if (key && strlen(key + 1) == 16) {
          const uint64_t v = keyValue(key + 1);
          keep.push_back(v);
          if (!std::binary_search(have.begin(), have.end(), v)) missing.push_back(v);
        }
      } else if (!strncmp(line, "sync=", 5)) {
        st.nextSyncAt = strtoul(line + 5, nullptr, 10);
        const uint32_t t = nowEpoch();
        if (t && st.nextSyncAt > t) st.syncEveryS = st.nextSyncAt - t;
      } else if (!strncmp(line, "hold=", 5)) {
        st.holdS = strtoul(line + 5, nullptr, 10);
      } else if (!strncmp(line, "now=", 4)) {
        const uint32_t real = strtoul(line + 4, nullptr, 10);
        if (real > 1600000000) setClock(real);
      } else if (!strncmp(line, "orientation=", 12)) {
        setOrientation(String(line + 12));
      } else if (!strncmp(line, "firmware=", 9)) {
        firmware = String(line + 9);
      }
    }
    if (keysOut) keysOut.close();
    if (dashOut) dashOut.close();
    if (planOut) planOut.close();
    if (m) m.close();
  }

  if (!dashLines) {
    // Nothing listed: never treat that as "delete everything on the card".
    strlcpy(st.lastResult, "server sent nothing", sizeof st.lastResult);
    return SyncResult::NoServer;
  }

  // A new firmware first: it restarts the X4 and the sync starts over with it.
  at("sync: firmware check");
  if (firmware.length() && firmware != FW_VERSION) {
    client->stop();  // its TLS buffers are needed for the update
    maybeUpdateFirmware(firmware, progress);
  }

  // Download what's missing, on the same connection. POWER stops (the rest comes next time).
  at("sync: downloading frames");
  std::sort(missing.begin(), missing.end());
  missing.erase(std::unique(missing.begin(), missing.end()), missing.end());  // a frame can be listed twice
  size_t failed = 0, done = 0;
  char key[17];
  screens::Progress view = syncView(2, "Downloading");
  const uint32_t startedAt = millis();
  uint32_t drawnAt = 0;
  if (progress) armStop();  // a failed update let go of it
  for (const uint64_t v : missing) {
    if (stopping()) break;
    keyName(v, key);
    if (progress && missing.size() > 4 && (!done || millis() - drawnAt > 5000)) {
      view.done = done, view.total = missing.size();
      view.left = String((unsigned)done) + " of " + String((unsigned)missing.size()) + " frames";
      if (done >= 10) {
        const uint32_t s = (uint64_t)(millis() - startedAt) * (missing.size() - done) / done / 1000;
        view.right = s < 60 ? String("less than a minute left") : "about " + String((s + 30) / 60) + " min left";
      }
      drawProgress(view);
      drawnAt = millis();
    }
    if (!downloadFrame(http, *client, key)) failed++;
    done++;
    if (batteryPercent() > 0 && batteryPercent() < LOW_BATTERY_SYNC) break;  // finish next time
  }
  if (stopping()) {
    bool any = false;
    for (const auto& d : dashes) any |= d.present;
    if (any) {
      syncDownloaded = done - failed;
      return stopped();
    }
    failed += missing.size() - done;  // a first sync: show what there is
  }
  syncDownloaded = done - failed;
  syncFailed = failed;
  at("sync: sending the log");
  uploadLog(http, *client);
  http.end();
  client->stop();  // the TLS buffers back before the files are swapped

  at("sync: swapping files");
  for (auto& t : st.pickAt) t = 0;  // the server has these: the new plan starts from them
  st.cardMB = (uint32_t)((uint64_t)keep.size() * QUICK_FRAME_BYTES >> 20);
  // Swap the new dashboard files in.
  for (uint8_t n = 0; n < MAX_DASH; n++) {
    const String fresh = keysPath(n) + ".new";
    SdMan.remove(keysPath(n).c_str());
    if (SdMan.exists(fresh.c_str())) SdMan.rename(fresh.c_str(), keysPath(n).c_str());
  }
  SdMan.remove((String(SD_ROOT) + "/dash.txt").c_str());
  SdMan.rename((String(SD_ROOT) + "/dash.new").c_str(), (String(SD_ROOT) + "/dash.txt").c_str());
  SdMan.remove((String(SD_ROOT) + "/plan.txt").c_str());
  SdMan.rename((String(SD_ROOT) + "/plan.new").c_str(), (String(SD_ROOT) + "/plan.txt").c_str());
  loadDashInfo();

  // Forget frames nothing refers to any more, and hidden highlights the server has dropped.
  std::sort(keep.begin(), keep.end());
  const size_t hiddenBefore = hiddenKeys.size();
  hiddenKeys.erase(std::remove_if(hiddenKeys.begin(), hiddenKeys.end(),
                                  [&](uint64_t v) { return !std::binary_search(keep.begin(), keep.end(), v); }),
                   hiddenKeys.end());
  if (hiddenKeys.size() != hiddenBefore) saveHidden();
  for (const uint64_t v : have) {
    if (std::binary_search(keep.begin(), keep.end(), v)) continue;
    keyName(v, key);
    SdMan.remove(framePath(key).c_str());
  }

  {  // what the plan says now (it knows the hold and the day)
    uint8_t d;
    int16_t k;
    planTarget(nowEpoch(), d, k);
    st.dash = d, st.item = k;
  }
  if (failed) snprintf(st.lastResult, sizeof st.lastResult, "%u frames missing", (unsigned)failed);
  else strlcpy(st.lastResult, "OK", sizeof st.lastResult);
  if (!failed) st.lastSync = nowEpoch();
  at("sync: done");
  return failed ? SyncResult::Partial : SyncResult::Ok;
}

// Connects if needed, syncs, and shows what the server says to show now.
static void logSync(const char* why, SyncResult r, uint32_t t0, uint32_t wifiMs) {
  static const char* const NAMES[] = {"ok", "no server", "token rejected", "partial", "server still preparing",
                                      "cancelled"};
  char l[200];
  snprintf(l, sizeof l, "%s: %s (%s), wifi %.1f s, manifest %.1f s, %u new frames, %u failed, %.1f s, battery %u%%, %u mV, clock x%.4f",
           why, NAMES[(int)r], st.lastResult, wifiMs / 1000.0, syncManifestMs / 1000.0, (unsigned)syncDownloaded,
           (unsigned)syncFailed, (millis() - t0) / 1000.0, (unsigned)batteryPercent(), (unsigned)batteryMv(), clockRate());
  appendLog(l);
}

static bool serverBuilding = false;  // the last sync found the server busy drawing, not missing
static const char* syncWhy = nullptr;  // for the log, when it isn't the timer or the menu

static SyncResult syncAndShow(EInkDisplay::RefreshMode mode, bool progress) {
  const uint32_t t0 = millis();
  syncDownloaded = syncFailed = syncManifestMs = 0;
  const char* why = syncWhy ? syncWhy : esp_sleep_get_wakeup_cause() == ESP_SLEEP_WAKEUP_TIMER ? "timer" : "manual";
  uint32_t wifiMs = 0;
  progressUp = false;
  armStop();
  // POWER was pressed: back to the dashboard that was on screen.
  auto cancelled = [&]() {
    disarmStop();
    freeink::PowerManager::waitForPowerButtonRelease();
    input.update();
    strlcpy(st.lastResult, "stopped", sizeof st.lastResult);
    if (!st.onScreenIsDash && !showItem(st.dash, st.item, EInkDisplay::HALF_REFRESH, liveBadge, false) &&
        !showFrame(st.curKey, EInkDisplay::HALF_REFRESH))
      messageScreen("Sync stopped", "Nothing on the SD card yet.", "Menu (POWER) > Sync now", "to try again.");
    logSync(why, SyncResult::Cancelled, t0, wifiMs);
    return SyncResult::Cancelled;
  };
  if (WiFi.status() != WL_CONNECTED) {
    if (progress) drawProgress(syncView(0, "Connecting", storedSsid()));
    const bool up = wifiConnect(true);
    wifiMs = millis() - t0;
    if (stopping()) return cancelled();
    if (!up) {
      disarmStop();
      strlcpy(st.lastResult, "no WiFi", sizeof st.lastResult);
      logSync(why, SyncResult::NoServer, t0, wifiMs);
      return SyncResult::NoServer;
    }
  }
  rememberWifi();
  if (progress) drawProgress(syncView(1, "Checking what's new"));
  SyncResult r = syncNow(progress);
  // A first sync: the server may need minutes to draw everything. Wait where someone is
  // looking (up to 10 minutes, POWER stops); a timed wake just tries again next time.
  const uint32_t waitStart = millis();
  while (r == SyncResult::Building && progress && !stopping() && millis() - waitStart < 10 * 60 * 1000UL) {
    screens::Progress p = syncView(1, "The server is drawing");
    p.detail = buildingTotal ? "The download starts when every frame is ready." : "It is getting the data first.";
    p.done = buildingDone, p.total = buildingTotal;
    p.left = String(buildingDone) + " of " + String(buildingTotal) + " frames";
    armStop();
    drawProgress(p);
    const uint32_t t = millis();
    while (millis() - t < 10000 && !stopping()) delay(20);
    if (!stopping()) r = syncNow(progress);
  }
  if (r == SyncResult::Cancelled || stopping()) {
    if (r != SyncResult::Ok && r != SyncResult::Partial) return cancelled();
    freeink::PowerManager::waitForPowerButtonRelease();  // pressed as it finished: nothing left to stop
    input.update();
  }
  disarmStop();
  logSync(why, r, t0, wifiMs);
  serverBuilding = r == SyncResult::Building;
  if (serverBuilding) return SyncResult::NoServer;  // try again later
  if (r == SyncResult::Rejected) {
    messageScreen("Not authorised", "The server rejected this", "device token.", "Menu > WiFi setup", "to change it.");
    return r;
  }
  if (r != SyncResult::NoServer) {
    st.failures = 0;
    if (mode == EInkDisplay::FULL_REFRESH || (st.dash < MAX_DASH && dashes[st.dash].full)) mode = EInkDisplay::FULL_REFRESH;
    if (!showItem(st.dash, st.item, mode, liveBadge, false) && !st.onScreenIsDash)
      messageScreen("Not everything is here yet", "This dashboard's frame didn't download.", "The next sync tries again.");
  }
  return r;
}

// ---- telling the server the Daily Review is done -----------------------------------
// Sent by a task of its own while the buttons go on working. It only uses the network
// (not the card, the screen or the state). If it doesn't get through, st.reviewPending
// stays set and the next sync tells the server.
static volatile bool reviewRunning = false;
static volatile int reviewCode = 0;
static bool reviewStarted = false;
static uint32_t reviewAt = 0;

static void reviewTask(void*) {
  int code = -1;
  if (wifiConnect(true)) {
    std::unique_ptr<WiFiClient> client(makeClient());  // outlives http, see syncNow
    HTTPClient http;
    http.setTimeout(20000);
    if (http.begin(*client, serverUrl + "/api/device/review-done")) {
      http.addHeader("Authorization", "Bearer " + deviceToken);
      code = http.POST("");
      http.end();
    }
  }
  reviewCode = code;
  reviewRunning = false;
  vTaskDelete(nullptr);
}

static void sendReviewDone() {
  st.reviewPending = true;
  if (reviewStarted || serverUrl.isEmpty()) return;
  reviewAt = millis();
  reviewRunning = true;
  reviewStarted = xTaskCreate(reviewTask, "review", 12 * 1024, nullptr, 1, nullptr) == pdPASS;
  if (!reviewStarted) reviewRunning = false;
}

// Called while awake: notes how it went once the task is done.
static void pollReview() {
  if (!reviewStarted || reviewRunning) return;
  reviewStarted = false;
  if (reviewCode == 200) st.reviewPending = false;
  appendLog(String("review done on the X4: ") +
            (reviewCode == 200 ? String("sent") : "not sent yet (" + String((int)reviewCode) + "), the next sync tells it") + ", " +
            String((millis() - reviewAt) / 1000.0, 1) + " s");
}

// Before anything else uses WiFi, or turns it off.
static void finishReview() {
  while (reviewStarted && reviewRunning) delay(20);
  pollReview();
}

// ---- sleep -----------------------------------------------------------------
[[noreturn]] static void goToSleep(uint32_t seconds) {
  at("going to sleep");
  const bool sending = reviewStarted;  // then the screen first, WiFi goes off after it
  if (!sending) {
    WiFi.disconnect(true);
    WiFi.mode(WIFI_OFF);
  }
  freeink::PowerManager::waitForPowerButtonRelease();
  sideLive = false;  // asleep, the screen is just the dashboard
  if (st.quickOnScreen || (!st.onScreenIsDash && st.curKey[0]) || (sideOnScreen && !sideAreaFlat())) {
    // browsing was in quick black and white: asleep it's 4 grays (and never asleep on top
    // of the menu or a message: back to the dashboard)
    showFrame(st.curKey, st.onScreenIsDash ? EInkDisplay::HALF_REFRESH : EInkDisplay::FULL_REFRESH, Status::Asleep);
  } else {
    drawStatus(Status::Asleep);  // already in 4 grays: the moon in its corner, the icons off
  }
  if (sending) {
    finishReview();
    WiFi.disconnect(true);
    WiFi.mode(WIFI_OFF);
  }
  display.deepSleep();
  freeink::PowerManager::powerDownRailsForSleep();

  // Keep the battery MOSFET latched on so the RTC timer can wake us. (CrossPoint
  // drives this LOW on sleep, which is a real power-off.)
  gpio_hold_dis(BATTERY_LATCH);
  gpio_set_direction(BATTERY_LATCH, GPIO_MODE_OUTPUT);
  gpio_set_level(BATTERY_LATCH, 1);
  gpio_hold_en(BATTERY_LATCH);

  // `seconds` of real time: the sleep timer runs on the same drifting clock
  if (seconds > 0) esp_sleep_enable_timer_wakeup(static_cast<uint64_t>(seconds / clockRate() * 1e6));
  freeink::PowerManager::armPowerButtonWakeup();
  freeink::PowerManager::deepSleep();
}

[[noreturn]] static void powerOff() {
  messageScreen("Off", "Hold POWER to turn on.");
  finishReview();
  WiFi.mode(WIFI_OFF);
  freeink::PowerManager::waitForPowerButtonRelease();
  display.deepSleep();
  freeink::PowerManager::powerDownRailsForSleep();
  // Drop the battery latch: true off on battery, wake only by power button.
  gpio_hold_dis(BATTERY_LATCH);
  gpio_set_direction(BATTERY_LATCH, GPIO_MODE_OUTPUT);
  gpio_set_level(BATTERY_LATCH, 0);
  gpio_hold_en(BATTERY_LATCH);
  freeink::PowerManager::armPowerButtonWakeup();
  freeink::PowerManager::deepSleep();
}

// ---- WiFi / server setup portal ---------------------------------------------
static void drawSetupScreen() {
  gfx.setRotation(gfxRotation());
  gfx.setTextColor(1);
  gfx.clear();
  const int16_t W = gfx.width(), H = gfx.height();
  gfx.fillRect(0, 0, W, 44, 1);
  gfx.setFont(&FreeSansBold12pt7b);
  gfx.setTextColor(0);
  gfx.setCursor(18, 30);
  gfx.print("inkdash setup");
  gfx.setTextColor(1);
  const bool wide = W > H;
  const int16_t qr = wide ? 170 : 150;
  // two QR codes side by side: join the network, then open the page
  const int16_t col = wide ? W / 4 : W / 4;
  const int16_t top = wide ? 80 : 90;
  const int16_t xs[2] = {static_cast<int16_t>(col - qr / 2), static_cast<int16_t>(3 * col - qr / 2)};
  drawQr("WIFI:T:nopass;S:" + String(PORTAL_SSID) + ";;", xs[0], top, qr);
  drawQr("http://192.168.4.1", xs[1], top, qr);
  gfx.setFont(&FreeSansBold12pt7b);
  const char* heads[2] = {"1. Join the WiFi", "2. Open the setup page"};
  const char* subs[2] = {"network: inkdash-setup", "or go to 192.168.4.1"};
  for (int k = 0; k < 2; k++) {
    int16_t bx, by;
    uint16_t bw, bh;
    gfx.setFont(&FreeSansBold12pt7b);
    gfx.getTextBounds(heads[k], 0, 0, &bx, &by, &bw, &bh);
    const int16_t cx = k == 0 ? col : 3 * col;
    gfx.setCursor(cx - bw / 2 - bx, top + qr + 44);
    gfx.print(heads[k]);
    gfx.setFont(&FreeSans9pt7b);
    gfx.getTextBounds(subs[k], 0, 0, &bx, &by, &bw, &bh);
    gfx.setCursor(cx - bw / 2 - bx, top + qr + 70);
    gfx.print(subs[k]);
  }
  gfx.setFont(&FreeSans9pt7b);
  gfx.centered("3. Pick your WiFi and enter the server URL and device token", H - 44);
  gfx.centered("(both are on the Device tab of the inkdash web UI)", H - 20);
  refresh(EInkDisplay::HALF_REFRESH);
  st.onScreenIsDash = false;
}

static void runSetupPortal() {
  drawSetupScreen();

  WiFiManager wm;
  wm.setDebugOutput(false);
  wm.setConfigPortalTimeout(600);
  wm.setTitle("inkdash");
  WiFiManagerParameter pServer("server", "Server URL (e.g. http://192.168.1.20:8080)", serverUrl.c_str(), 120);
  WiFiManagerParameter pToken("token", "Device token (from the inkdash web UI)", deviceToken.c_str(), 64);
  wm.addParameter(&pServer);
  wm.addParameter(&pToken);
  bool saved = false;
  wm.setSaveParamsCallback([&]() { saved = true; });
  wm.setSaveConfigCallback([&]() { saved = true; });
  wm.setBreakAfterConfig(true);

  const bool ok = wm.startConfigPortal(PORTAL_SSID);
  if (saved || ok) {
    String s = pServer.getValue();
    s.trim();
    if (s.length() && !s.startsWith("http")) s = "http://" + s;
    String t = pToken.getValue();
    t.trim();
    saveSettings(s, t);
  }
  resetState();
  ESP.restart();
}

// ---- device menu --------------------------------------------------------------
// A list navigated with the buttons: one rocker moves up and down (so do the side
// buttons), Select changes or runs the highlighted item, Back leaves. Settings are
// the server's: they are read from it when the menu opens and saved to it at once.
static void drawSignal(int16_t x, int16_t y, int rssi) {
  const int bars = rssi >= -55 ? 4 : rssi >= -65 ? 3 : rssi >= -75 ? 2 : rssi >= -85 ? 1 : 0;
  for (int b = 0; b < 4; b++) {
    const int16_t h = 4 + b * 4;
    if (b < bars) gfx.fillRect(x + b * 6, y + 16 - h, 4, h, 1);
    else gfx.drawRect(x + b * 6, y + 16 - h, 4, h, 1);
  }
}

static String kvGet(const String& body, const char* key) {
  const String k = String(key) + "=";
  int i = body.startsWith(k) ? 0 : body.indexOf("\n" + k);
  if (i < 0) return String();
  if (i > 0 || !body.startsWith(k)) i += 1;
  const int e = body.indexOf('\n', i);
  return body.substring(i + k.length(), e < 0 ? body.length() : e);
}

// GET or POST to the server's device API; returns the body, sets code (<0: unreachable).
static String deviceApi(const char* method, const String& path, int& code) {
  code = -1;
  if (serverUrl.isEmpty() || WiFi.status() != WL_CONNECTED) return String();
  // The client must outlive http: HTTPClient keeps a pointer to it for a kept-alive
  // connection and stops it when it is destroyed. Deleting the client first (as up to
  // 1.13.0) made that a use-after-free: the crash at the end of every sync.
  std::unique_ptr<WiFiClient> client(makeClient());
  HTTPClient http;
  String body;
  if (http.begin(*client, serverUrl + path)) {
    http.setTimeout(60000);  // the server may be downloading a firmware release
    http.addHeader("Authorization", "Bearer " + deviceToken);
    code = strcmp(method, "POST") == 0 ? http.POST("") : http.GET();
    if (code == 200) body = http.getString();
    http.end();
  }
  return body;
}

// Erase and reformat the SD card (SdFat picks FAT32 or exFAT by size), then mount it
// again and forget what was synced so the next sync starts over.
static bool formatCard() {
  messageScreen("Formatting the SD card", "Don't remove it.");
  FsBlockDeviceInterface* dev = SdMan.detachFilesystemForRawAccess();
  bool ok = false;
  if (dev) {
    uint8_t* buf = (uint8_t*)malloc(512);
    if (buf) {
      FsFormatter formatter;
      ok = formatter.format(dev, buf);
      free(buf);
    }
  }
  const bool mounted = SdMan.begin() && SdMan.ready();
  st.lastSync = 0;
  st.nextSyncAt = 0;  // if the sync on leaving the menu fails, the next timed wake tries again
  st.curKey[0] = 0;
  st.onScreenIsDash = false;
  if (mounted) SdMan.mkdir("/inkdash/f");
  loadDashInfo();  // nothing now: the buttons say so until the sync
  Serial.printf("[sd] format %s, mount %s\n", ok ? "ok" : "FAILED", mounted ? "ok" : "FAILED");
  return ok && mounted;
}

enum MenuItem : uint8_t { M_CONNECT, M_SCHEDULE, M_UPDATE, M_WIFI, M_FORMAT, M_RESTART, M_OFF, M_COUNT };
static const char* const MENU_LABELS[M_COUNT] = {"Sync now", "Schedule", "Firmware", "WiFi setup", "Format SD card",
                                                 "Restart", "Power off"};
// section headings shown above these items
static const char* menuSection(uint8_t i) {
  return i == M_CONNECT ? "DATA" : i == M_UPDATE ? "SYSTEM" : nullptr;
}

struct MenuState {
  uint8_t sel = 0;
  String offered, server, syncs;
  String note;
  String installable;  // a firmware version ready to install after "Check for updates"
  bool resync = false;  // the card was formatted: sync on the way out
  bool formatArmed = false;  // "Format SD card" pressed once; the second press erases
  uint32_t cardTotalMB = 0;  // the card's size (read once per menu)
};
static MenuState menu;

static void loadServerSettings() {
  int code;
  const String b = deviceApi("GET", "/api/device/settings", code);
  st.serverOk = code == 200;
  if (code != 200) return;
  menu.offered = kvGet(b, "offered");
  menu.server = kvGet(b, "server");
  menu.syncs = kvGet(b, "syncs");
  setOrientation(kvGet(b, "orientation"));
}

static String connectionValue() {
  if (WiFi.status() != WL_CONNECTED) return "offline";
  return st.serverOk ? "online" : "no server";
}

// "12 min ago" for the last complete sync.
static String syncAge() {
  const uint32_t now = nowEpoch();
  if (!st.lastSync || !now || now < st.lastSync) return st.lastSync ? String("synced") : String("never");
  const uint32_t m = (now - st.lastSync) / 60;
  if (m < 1) return "just now";
  if (m < 90) return String(m) + " min ago";
  if (m < 48 * 60) return String(m / 60) + " h ago";
  return String(m / 1440) + " days ago";
}

static String menuValue(uint8_t i) {
  switch (i) {
    case M_CONNECT:
      return connectionValue();
    case M_UPDATE:
      return menu.installable.length() ? "install " + menu.installable : String(FW_VERSION);
    case M_FORMAT: {
      if (menu.formatArmed) return "press again";
      // inkdash's frames as counted at the last sync: adding up the card's free space
      // means reading its whole allocation table, seconds on a big card
      if (!menu.cardTotalMB) return String(st.cardMB) + " MB";
      return String(st.cardMB) + " MB of " + (menu.cardTotalMB >= 2048 ? String(menu.cardTotalMB / 1024) + " GB"
                                                                       : String(menu.cardTotalMB) + " MB");
    }
    default:
      return String();
  }
}

// Which physical buttons move the highlight: of the Left/Right pair, the one that comes
// first as the X4 is held goes up.
static void navButtons(uint8_t& up, uint8_t& down) {
  uint8_t fb[SLOTS];
  frontButtons(fb);
  up = down = 0xFF;
  for (uint8_t i = 0; i < SLOTS; i++) {
    if (fb[i] != InputManager::BTN_LEFT && fb[i] != InputManager::BTN_RIGHT) continue;
    if (up == 0xFF) up = fb[i];
    else down = fb[i];
  }
}

// Small boxed hints right next to the four front buttons, as CrossPoint does.
static constexpr int16_t HINT_AT[SLOTS] = {78, 183, 298, 403};  // button centres along their edge
static constexpr int16_t HINT_BAND = 82;                         // room the hints take at that edge
static void drawHints(const char* const labels[SLOTS]) {
  gfx.setFont(&FreeSans9pt7b);
  const int16_t W = gfx.width(), H = gfx.height();
  const uint8_t r = gfxRotation();
  for (uint8_t i = 0; i < SLOTS; i++) {
    if (!labels[i] || !*labels[i]) continue;
    int16_t bx, by;
    uint16_t tw, th;
    gfx.getTextBounds(labels[i], 0, 0, &bx, &by, &tw, &th);
    const int16_t w = max<int16_t>(66, tw + 18), h = 28;
    int16_t x, y;
    if (buttonsOnSide()) {
      x = r == 0 ? W - w - 6 : 6;
      y = HINT_AT[i] - h / 2;
    } else {
      x = HINT_AT[i] - w / 2;
      y = r == 1 ? H - h - 4 : 4;
    }
    gfx.fillRoundRect(x, y, w, h, 6, 0);
    gfx.drawRoundRect(x, y, w, h, 6, 1);
    gfx.setTextColor(1);
    gfx.setCursor(x + (w - tw) / 2 - bx, y + h / 2 + th / 2 - 1);
    gfx.print(labels[i]);
  }
}

static void contentRect(int16_t& left, int16_t& top, int16_t& right, int16_t& bottom) {
  const int16_t W = gfx.width(), H = gfx.height();
  const uint8_t r = gfxRotation();
  left = r == 2 ? HINT_BAND : 0;
  right = r == 0 ? W - HINT_BAND : W;
  top = r == 3 ? 38 : 0;
  bottom = r == 1 ? H - 38 : H;
}

static void drawMenu() {
  gfx.setRotation(gfxRotation());
  gfx.setTextWrap(false);
  gfx.setTextColor(1);
  gfx.clear();
  int16_t left, top, right, bottom;
  contentRect(left, top, right, bottom);
  const int16_t cw = right - left;
  int16_t bx, by;
  uint16_t bw, bh;

  // header: name, connection, battery
  gfx.setFont(&FreeSansBold12pt7b);
  gfx.setCursor(left + 20, top + 32);
  gfx.print("inkdash");
  gfx.setFont(&FreeSans9pt7b);
  char pct[8];
  snprintf(pct, sizeof pct, "%u%%", batteryPercent());
  gfx.getTextBounds(pct, 0, 0, &bx, &by, &bw, &bh);
  screens::battery(gfx, right - 48, top + 18, batteryPercent(), 1);
  gfx.setCursor(right - 56 - bw, top + 30);
  gfx.print(pct);
  const String conn = connectionValue();
  gfx.getTextBounds(conn.c_str(), 0, 0, &bx, &by, &bw, &bh);
  int16_t cx = right - 56 - 14 - bw - (WiFi.status() == WL_CONNECTED ? 28 : 0) - 30;
  if (WiFi.status() == WL_CONNECTED) drawSignal(cx, top + 15, WiFi.RSSI());
  gfx.setCursor(cx + (WiFi.status() == WL_CONNECTED ? 32 : 0), top + 30);
  gfx.print(conn);
  gfx.drawFastHLine(left + 16, top + 46, cw - 32, 1);

  // the list
  const bool twoCol = cw >= 600;
  const int16_t listW = twoCol ? 350 : cw;
  const int16_t rowH = 30;
  int16_t y = top + 56;
  for (uint8_t i = 0; i < M_COUNT; i++) {
    if (const char* sec = menuSection(i)) {
      gfx.setFont(&FreeSansBold9pt7b);
      gfx.setTextColor(1);
      gfx.setCursor(left + 22, y + 18);
      gfx.print(sec);
      y += 24;
    }
    const bool on = i == menu.sel;
    if (on) gfx.fillRoundRect(left + 12, y, listW - 24, rowH - 2, 6, 1);
    gfx.setTextColor(on ? 0 : 1);
    gfx.setFont(&FreeSans9pt7b);
    gfx.setCursor(left + 22, y + 20);
    gfx.print(MENU_LABELS[i]);
    const String v = menuValue(i);
    if (v.length()) {
      gfx.getTextBounds(v.c_str(), 0, 0, &bx, &by, &bw, &bh);
      gfx.setCursor(left + listW - 22 - bw, y + 20);
      gfx.print(v);
    }
    y += rowH;
  }
  gfx.setTextColor(1);

  // details of the highlighted item: beside the list, or under it in portrait
  int16_t dx = twoCol ? left + listW + 16 : left + 22;
  int16_t dy = twoCol ? top + 80 : y + 22;
  if (twoCol) gfx.drawFastVLine(left + listW + 2, top + 60, bottom - top - 70, 1);
  gfx.setFont(&FreeSans9pt7b);
  auto line = [&](const String& s) {
    if (dy > bottom - 8) return;
    screens::put(gfx, screens::fit(gfx, s, right - 14 - dx), dx, dy);
    dy += 22;
  };
  auto heading = [&](const char* s) {
    gfx.setFont(&FreeSansBold9pt7b);
    line(s);
    gfx.setFont(&FreeSans9pt7b);
  };
  switch (menu.sel) {
    case M_CONNECT:
      line("Last sync: " + syncAge() + (st.lastResult[0] ? String(" (") + st.lastResult + ")" : String()));
      {
        const uint32_t now = nowEpoch();
        if (now && st.nextSyncAt > now) {
          const uint32_t m = (st.nextSyncAt - now) / 60;
          line("Next one in about " + (m >= 90 ? String((m + 30) / 60) + " h." : String(m) + " min."));
        }
        if (menu.syncs.length()) line("Syncs at " + menu.syncs + ".");
      }
      dy += 6;
      line("Between syncs the X4 shows what's");
      line("on its SD card, without WiFi.");
      dy += 6;
      heading("WiFi");
      if (WiFi.status() == WL_CONNECTED) {
        line(WiFi.SSID() + "  (" + WiFi.RSSI() + " dBm)");
      } else {
        line(storedSsid().length() ? storedSsid() + " (off until needed)" : String("No network saved"));
      }
      heading("Server");
      line(serverUrl.length() ? serverUrl : String("not set"));
      dy += 6;
      line("Select syncs now.");
      break;
    case M_SCHEDULE: {
      // what's on and what comes after it; Select opens the whole of it
      const uint32_t now = nowEpoch();
      if (st.chosenDash >= 0 && holdActive(now)) {
        line("You picked a dashboard: the schedule");
        line("carries on in a few minutes.");
        dy += 6;
      }
      uint8_t shown = 0;
      for (const auto& r : planR) {
        if (now && r.z <= now) continue;
        if (shown == 2) break;
        const bool cur = now && r.a <= now;
        heading(cur ? "Now" : shown ? "Then" : "Next");
        line(r.span + "  " + r.name);
        if (r.what.length()) dy += 22 * screens::wrap(gfx, r.what, dx, dy, right - 14 - dx, 22, 3);
        dy += 10;
        shown++;
      }
      if (shown) line("Select shows all of it.");
      else if (planR.empty()) line("Nothing planned: the screen stays"), line("as it is until you press a button.");
      else line("Nothing more until the next sync.");
      break;
    }
    case M_UPDATE:
      line(String("This X4 runs ") + FW_VERSION);
      if (menu.server.length()) line("Server: inkdash " + menu.server);
      if (menu.offered.length()) line("Offered: " + menu.offered);
      dy += 6;
      line(menu.installable.length() ? "Select installs it now." : "Select checks GitHub for a release.");
      break;
    case M_WIFI:
      line("Opens the inkdash-setup network");
      line("to change WiFi, server or token.");
      break;
    case M_FORMAT:
      line("Erases the whole card, not just");
      line("inkdash's frames, and formats it");
      line("(FAT32, or exFAT above 32 GB).");
      dy += 6;
      line("The next sync downloads every");
      line("frame again; the menu syncs");
      line("when you close it.");
      dy += 6;
      line(menu.formatArmed ? "Select again to erase. Any other" : "Select twice to format.");
      if (menu.formatArmed) line("button cancels.");
      break;
    case M_RESTART:
      line("Starts the firmware again.");
      break;
    case M_OFF:
      line("Turns the X4 off; it no longer");
      line("refreshes. Hold POWER to start.");
      break;
  }
  if (menu.note.length()) {
    dy += 10;
    heading(menu.note.c_str());
  }

  uint8_t fb[SLOTS], up, down;
  frontButtons(fb);
  navButtons(up, down);
  const char* labels[SLOTS];
  for (uint8_t i = 0; i < SLOTS; i++) {
    labels[i] = fb[i] == InputManager::BTN_BACK ? "Back" : fb[i] == InputManager::BTN_CONFIRM ? "Select"
              : fb[i] == up                     ? "Up"
                                                : "Down";
  }
  drawHints(labels);
  refresh(EInkDisplay::FAST_REFRESH);
  st.onScreenIsDash = false;
}

// The whole schedule, a page at a time: what's on now, then the rest of today and tomorrow.
// Back leaves; POWER closes the menu too (true).
static bool runSchedule() {
  const uint32_t now = nowEpoch();
  std::vector<screens::Part> parts;
  for (const auto& p : planR)
    if (!now || p.z > now) parts.push_back(p);
  if (parts.empty()) return false;
  gfx.setRotation(gfxRotation());
  screens::Rect r;
  contentRect(r.left, r.top, r.right, r.bottom);
  std::vector<size_t> pages;
  for (size_t i = 0; i < parts.size(); i = screens::schedulePage(gfx, r, parts, i, now, false)) pages.push_back(i);
  size_t page = 0;
  bool redraw = true;
  for (uint32_t last = millis(); millis() - last < 60000; delay(10)) {
    if (redraw) {
      redraw = false;
      gfx.clear();
      screens::header(gfx, r, "Schedule", batteryPercent(),
                      pages.size() > 1 ? String((unsigned)page + 1) + " of " + String((unsigned)pages.size()) : String());
      screens::schedulePage(gfx, r, parts, pages[page], now, true);
      uint8_t fb[SLOTS], up, down;
      frontButtons(fb);
      navButtons(up, down);
      const char* labels[SLOTS];
      for (uint8_t i = 0; i < SLOTS; i++)
        labels[i] = fb[i] == InputManager::BTN_BACK ? "Back"
                    : fb[i] == up && page           ? "Up"
                    : fb[i] == down && page + 1 < pages.size() ? "Down" : "";
      drawHints(labels);
      refresh(EInkDisplay::FAST_REFRESH);
    }
    input.update();
    pollReview();
    uint8_t up, down;
    navButtons(up, down);
    if (input.wasAnyPressed()) last = millis();
    if ((input.wasPressed(up) || input.wasPressed(prevPageButton())) && page) page--, redraw = true;
    if ((input.wasPressed(down) || input.wasPressed(nextPageButton())) && page + 1 < pages.size()) page++, redraw = true;
    if (input.wasPressed(InputManager::BTN_BACK)) return false;
    if (input.wasPressed(InputManager::BTN_POWER)) {
      freeink::PowerManager::waitForPowerButtonRelease();
      input.update();
      return true;
    }
  }
  return true;
}

// Connects (or reconnects) to the saved WiFi and syncs. True when the dashboard is on screen.
static bool connectNow() {
  WiFi.disconnect();
  st.wifiChannel = 0;  // full scan, in case the router changed
  liveBadge = Status::Awake;
  menu.resync = false;
  const SyncResult r = syncAndShow(EInkDisplay::HALF_REFRESH, true);
  if (r == SyncResult::NoServer) {
    menu.note = WiFi.status() == WL_CONNECTED ? "WiFi works; the server doesn't answer." : "No WiFi. Try WiFi setup.";
    return false;
  }
  return r != SyncResult::Rejected;
}

static void checkForUpdates() {
  if (WiFi.status() != WL_CONNECTED && !wifiConnect(true)) {
    menu.note = "No WiFi.";
    return;
  }
  if (menu.installable.length()) {  // second press: install
    if (batteryPercent() < 20) {
      menu.note = "Charge to 20% first.";
      return;
    }
    maybeUpdateFirmware(menu.installable, true, true);  // reboots on success
    menu.note = "Update failed.";
    return;
  }
  menu.note = "Checking...";
  drawMenu();
  int code;
  const String b = deviceApi("POST", "/api/device/update", code);
  st.serverOk = code == 200;
  if (code != 200) {
    menu.note = code < 0 ? "No server." : "Server said HTTP " + String(code);
    return;
  }
  menu.offered = kvGet(b, "offered");
  const String err = kvGet(b, "error");
  if (menu.offered.length() && menu.offered != FW_VERSION) {
    menu.installable = menu.offered;
    menu.note = menu.offered + " is ready: Select installs.";
  } else if (err.length()) {
    menu.note = err;
  } else {
    menu.note = "Up to date.";
  }
}

// Runs until Back (or POWER) leaves, or a minute without a press. True when a long
// POWER press asked to sleep.
static bool runMenu() {
  menu.formatArmed = false;
  if (!menu.cardTotalMB) menu.cardTotalMB = (uint32_t)(SdMan.sdTotalBytes() >> 20);
  menu.note = "";
  menu.installable = "";
  if (WiFi.status() == WL_CONNECTED && !reviewStarted) loadServerSettings();
  drawMenu();
  uint32_t last = millis(), powerDownAt = 0;
  bool sleep = false;
  while (millis() - last < 60000) {
    input.update();
    uint8_t up, down;
    navButtons(up, down);
    bool redraw = false;
    if (input.wasPressed(up) || input.wasPressed(prevPageButton())) {
      menu.sel = (menu.sel + M_COUNT - 1) % M_COUNT;
      menu.note = "";
      menu.formatArmed = false;
      redraw = true;
    }
    if (input.wasPressed(down) || input.wasPressed(nextPageButton())) {
      menu.sel = (menu.sel + 1) % M_COUNT;
      menu.note = "";
      menu.formatArmed = false;
      redraw = true;
    }
    if (input.wasPressed(InputManager::BTN_BACK)) break;
    // POWER: a short press closes the menu, a long one puts the X4 to sleep
    if (input.wasPressed(InputManager::BTN_POWER)) powerDownAt = millis();
    if (powerDownAt && input.isPressed(InputManager::BTN_POWER) && millis() - powerDownAt > LONG_PRESS_MS) {
      sleep = true;
      break;
    }
    if (input.wasReleased(InputManager::BTN_POWER) && powerDownAt) break;
    if (input.wasPressed(InputManager::BTN_CONFIRM)) {
      redraw = true;
      if (menu.sel != M_SCHEDULE) finishReview();  // the rest may use WiFi or restart
      switch (menu.sel) {
        case M_SCHEDULE:
          if (runSchedule()) last = 0;  // out of the menu
          break;
        case M_CONNECT:
          if (connectNow()) return false;
          break;
        case M_UPDATE:
          checkForUpdates();
          break;
        case M_WIFI:
          runSetupPortal();
          break;
        case M_FORMAT:
          if (!menu.formatArmed) {
            menu.formatArmed = true;
          } else {
            menu.formatArmed = false;
            menu.note = formatCard() ? "Card formatted" : "Formatting failed";
            menu.resync = true;
          }
          break;
        case M_RESTART:
          messageScreen("Restarting", "");
          ESP.restart();
          break;
        case M_OFF:
          powerOff();
      }
    }
    if (!last) break;
    if (input.wasAnyPressed()) last = millis();
    if (redraw) drawMenu();
    pollReview();
    delay(10);
  }
  if (menu.resync) {  // the card was formatted
    menu.resync = false;
    finishReview();
    liveBadge = sleep ? Status::Asleep : Status::Awake;
    if (syncAndShow(EInkDisplay::HALF_REFRESH, true) != SyncResult::NoServer) return sleep;
  }
  if (sleep) return true;
  if (!showFrame(st.curKey, EInkDisplay::HALF_REFRESH)) {
    display.clearScreen(0xFF);
    refresh(EInkDisplay::HALF_REFRESH);
  }
  return false;
}

// ---- low battery ------------------------------------------------------------------
// Below LOW_BATTERY the X4 stops fetching and shows an empty battery until it is
// charged; it checks again every few hours.
static constexpr uint8_t LOW_BATTERY = 5, BATTERY_OK_AGAIN = 10;
static constexpr uint32_t LOW_BATTERY_CHECK_S = 3 * 3600;
static void drawLowBattery() {
  gfx.setRotation(gfxRotation());
  gfx.setTextColor(1);
  gfx.clear();
  const int16_t W = gfx.width(), H = gfx.height();
  const int16_t bw = 180, bh = 90, x = (W - bw) / 2, y = H / 2 - bh - 30;
  for (int k = 0; k < 5; k++) gfx.drawRoundRect(x + k, y + k, bw - 2 * k, bh - 2 * k, 14, 1);
  gfx.fillRoundRect(x + bw, y + bh / 2 - 18, 14, 36, 4, 1);
  gfx.fillRect(x + 14, y + 14, 14, bh - 28, 1);  // the last sliver
  gfx.setFont(&FreeSansBold18pt7b);
  gfx.centered("Battery low", y + bh + 64);
  gfx.setFont(&FreeSans9pt7b);
  gfx.centered("Charge the X4 to keep the dashboard updating.", y + bh + 104);
  gfx.centered("Refreshes are paused until then.", y + bh + 130);
  refresh(EInkDisplay::FULL_REFRESH);
  st.onScreenIsDash = false;
}

// ---- modes ----------------------------------------------------------------------
// After a failed sync: again in 15 minutes, then 30, 60, 120, and every two hours from there
// (the plan carries on meanwhile). A server busy drawing is up: again in 5 minutes.
static void retrySync() {
  const uint32_t now = nowEpoch();
  uint32_t wait = 300;
  if (!serverBuilding) {
    st.failures = min<uint8_t>(st.failures + 1, 4);
    wait = 900u << (st.failures - 1);
  }
  if (now) st.nextSyncAt = now + min<uint32_t>(wait, st.syncEveryS ? st.syncEveryS : 3 * 3600);
}

// Timed wake: sync with the server, show what it says, sleep. True if POWER stopped it.
static bool scheduledRefresh() {
  at("timed sync");
  liveBadge = Status::Asleep;  // the new frame goes on screen with the moon: we sleep right after
  st.sinceFull++;
  const auto mode = st.sinceFull >= FULL_REFRESH_EVERY || !st.onScreenIsDash ? EInkDisplay::FULL_REFRESH
                                                                              : EInkDisplay::HALF_REFRESH;
  const SyncResult r = syncAndShow(mode, !st.onScreenIsDash && !syncWhy);
  if (r == SyncResult::Cancelled) return true;  // POWER was pressed: someone wants the X4
  if (r == SyncResult::NoServer) {
    retrySync();
    return false;
  }
  if (mode == EInkDisplay::FULL_REFRESH) st.sinceFull = 0;
  st.failures = 0;
  return false;
}

static String wakeNote;  // logged with the time to the next wake, just before sleeping

// A timed wake between syncs: move on to what the plan says (next highlight, today's
// artwork, the schedule's dashboard) straight from the SD card. No WiFi.
static void offlineRefresh() {
  at("timed wake, no WiFi");
  setCpuFrequencyMhz(80);  // mostly waiting for the panel: half the clock does, for less current
  liveBadge = Status::Asleep;
  uint8_t dash;
  int16_t item;
  planTarget(nowEpoch(), dash, item);
  if (st.onScreenIsDash && dash == st.dash && item == st.item) {  // nothing changed
    wakeNote = "timer, no WiFi: nothing to change";
    return;
  }
  st.sinceFull++;
  const auto mode = st.sinceFull >= FULL_REFRESH_EVERY || !st.onScreenIsDash || dashes[dash].full
                        ? EInkDisplay::FULL_REFRESH
                        : EInkDisplay::HALF_REFRESH;
  st.dash = dash, st.item = item;
  const bool shown = showItem(dash, item, mode, Status::Asleep, false);
  if (shown && mode == EInkDisplay::FULL_REFRESH) st.sinceFull = 0;
  appendLog(String("timer, no WiFi: ") + (shown ? "showed" : "couldn't show") + " dashboard " + (dash + 1) + " item " +
            (item + 1) + ", " + powerNote());
}

// The next item for a side press. "previous" / "next" wrap round; on the Daily Review
// ("previous" / "review") they don't, and past its last highlight comes its last screen
// (item == count). "hide" is handled by the caller.
static int16_t stepItem(uint8_t n, int16_t k, int8_t dir) {
  const DashInfo& d = dashes[n];
  const char* action = dir < 0 ? d.left : d.right;
  if (!d.count) return k;
  const bool review = !strcmp(d.right, "review");
  if (!strcmp(action, "previous")) {
    if (review) return k > 0 ? min<int16_t>(k - 1, d.count - 1) : 0;
    return skipHidden(n, (k - 1 + d.count) % d.count, -1);
  }
  if (!strcmp(action, "next")) return skipHidden(n, (k + 1) % d.count, 1);
  if (!strcmp(action, "random") && d.count > 1) {  // any other item
    const int16_t r = (k + 1 + esp_random() % (d.count - 1)) % d.count;
    return skipHidden(n, r, 1);
  }
  if (!strcmp(action, "review")) return k + 1 < d.count ? k + 1 : (d.done[0] ? d.count : k);
  return k;
}

// Manual wake: everything comes from the SD card, without WiFi. Every press is read at
// once and shown in quick black and white; the 4 grays come back when it goes to sleep.
// The choice is remembered and told to the server at the next sync.
static void interactive(bool wokeByPower) {
  at("awake");
  // The press that woke us only wakes: let it go before reading buttons, so it isn't
  // also taken as "open the menu" (short) or "sleep again" (long).
  if (wokeByPower) freeink::PowerManager::waitForPowerButtonRelease();
  input.update();
  sideLive = true;
  drawStatus(Status::Awake);  // the eye and the side-button icons, at once
  if (!loadDashInfo()) {  // nothing on the card yet: the first sync
    liveBadge = Status::Awake;
    if (syncAndShow(EInkDisplay::FULL_REFRESH, true) == SyncResult::NoServer)
      messageScreen("Nothing to show yet", "The X4 couldn't reach the server.", "Menu (POWER) > Sync now",
                    "or check WiFi setup.");
    loadDashInfo();
  }

  uint32_t lastActivity = millis();
  uint32_t powerDownAt = 0;
  uint8_t front[SLOTS];
  auto choose = [&](uint8_t n, int16_t k) {
    lastActivity = millis();
    if (showItem(n, k, EInkDisplay::FAST_REFRESH, Status::Awake, true)) {
      st.chosenDash = n;
      st.chosenItem = k;
      st.chosenAt = nowEpoch();
      if (n < MAX_DASH) st.pickItem[n] = k, st.pickAt[n] = st.chosenAt;
    } else {
      drawStatus(Status::Offline);  // that one isn't on the card (yet)
    }
  };

  while (millis() - lastActivity < INTERACTIVE_TIMEOUT_MS) {
    input.update();
    pollReview();
    frontButtons(front);

    for (uint8_t i = 0; i < SLOTS; i++) {
      if (!input.wasPressed(front[i])) continue;
      if (!dashes[i].present) {
        lastActivity = millis();
        drawStatus(Status::Offline);
        continue;
      }
      // its current item (today's artwork, this hour's highlight...)
      choose(i, i == st.dash && st.chosenDash == i ? st.item : skipHidden(i, planCurrent(i, nowEpoch()), 1));
    }
    int8_t dir = 0;
    if (input.wasPressed(prevPageButton())) dir = -1;
    if (input.wasPressed(nextPageButton())) dir = 1;
    if (dir && st.dash < MAX_DASH && dashes[st.dash].present) {
      const DashInfo& d = dashes[st.dash];
      const char* action = dir < 0 ? d.left : d.right;
      if (!strcmp(action, "hide") && st.item < d.count) {
        // never show this highlight again; the server hears of it at the next sync
        char key[17];
        if (itemKey(st.dash, st.item, key) && !isHidden(key)) {
          hiddenKeys.push_back(keyValue(key));
          std::sort(hiddenKeys.begin(), hiddenKeys.end());
          saveHidden();
        }
        const int16_t k = skipHidden(st.dash, (st.item + 1) % d.count, 1);
        if (itemKey(st.dash, k, key) && !isHidden(key)) choose(st.dash, k);
        else drawStatus(Status::Offline);
      } else {
        const int16_t k = stepItem(st.dash, st.item, dir);
        if (k != st.item) {
          choose(st.dash, k);
          if (!strcmp(action, "review") && k == d.count) sendReviewDone();  // past the last highlight
        } else {
          lastActivity = millis();
        }
      }
    }

    // Power: a short press opens the menu, a long press sleeps.
    if (input.wasPressed(InputManager::BTN_POWER)) powerDownAt = millis();
    if (powerDownAt && input.isPressed(InputManager::BTN_POWER) && millis() - powerDownAt > LONG_PRESS_MS) return;
    if (input.wasReleased(InputManager::BTN_POWER) && powerDownAt) {
      powerDownAt = 0;
      if (runMenu()) return;
      freeink::PowerManager::waitForPowerButtonRelease();
      input.update();
      lastActivity = millis();
    }

    delay(10);
  }
}

// One last short connection before going dark, so the web UI says the battery is empty
// instead of the X4 just going quiet: the log, with the battery level. Skipped if WiFi
// doesn't come up quickly; it's not worth the last of the battery.
static void sayGoodbye(uint16_t bat) {
  if (serverUrl.isEmpty() || !hasStoredWifi() || !wifiConnect(true)) return;
  // The client must outlive http: HTTPClient keeps a pointer to it for a kept-alive
  // connection and stops it when it is destroyed. Deleting the client first (as up to
  // 1.13.0) made that a use-after-free: the crash at the end of every sync.
  std::unique_ptr<WiFiClient> client(makeClient());
  HTTPClient http;
  http.setTimeout(8000);
  if (http.begin(*client, serverUrl + "/api/device/battery-empty?bat=" + bat + "&mv=" + batteryMv())) {
    http.addHeader("Authorization", "Bearer " + deviceToken);
    http.POST("");
    http.end();
  }
  uploadLog(http, *client);
  WiFi.disconnect(true);
  WiFi.mode(WIFI_OFF);
}

// ---- entry ----------------------------------------------------------------------
// The default 8 KB stack for setup() is tight for a TLS connection, the manifest and the
// plan at once; a stack overflow is a crash.
SET_LOOP_TASK_STACK_SIZE(16 * 1024);

void setup() {
  BoardConfig::holdPowerRails();
  Serial.begin(115200);
  Serial.println(INKDASH_FW_MARKER);  // also keeps the marker in the binary

  const esp_sleep_wakeup_cause_t cause = esp_sleep_get_wakeup_cause();
  const esp_reset_reason_t reset = esp_reset_reason();
  char lastStage[sizeof crumb];  // where a crash happened (only meaningful after one)
  for (size_t i = 0; i < sizeof lastStage; i++) lastStage[i] = isprint((unsigned char)crumb[i]) ? crumb[i] : 0;
  lastStage[sizeof lastStage - 1] = 0;
  // A crash, a watchdog or a dip in the battery restarts the chip without anyone pressing
  // anything: carry on with the plan, asleep, instead of waking up as if POWER was pressed.
  const bool unexpected = cause == ESP_SLEEP_WAKEUP_UNDEFINED && st.magic == RTC_MAGIC &&
                          (reset == ESP_RST_PANIC || reset == ESP_RST_INT_WDT || reset == ESP_RST_TASK_WDT ||
                           reset == ESP_RST_WDT || reset == ESP_RST_BROWNOUT);
  // Restarted into a new firmware: 1 from a timed sync, 2 with someone watching. What was
  // on screen and the plan still hold, and the sync it interrupted comes first.
  prefs.begin("inkdash", false);
  const uint8_t updated = prefs.getUChar("ota_sync", 0);
  if (updated) prefs.remove("ota_sync");
  prefs.end();
  const bool keep = updated && reset == ESP_RST_SW && st.magic == RTC_MAGIC;
  if (!unexpected && !keep && (st.magic != RTC_MAGIC || cause == ESP_SLEEP_WAKEUP_UNDEFINED)) {
    // Cold boot: the frames stay on the card; what was on screen is forgotten.
    resetState();
  }

  freeink::applyXteinkDisplayController();  // SSD1677 or the newer UC8179 panel
  SPI.begin(EPD_SCLK, SPI_MISO, EPD_MOSI, EPD_CS);
  input.begin();
  display.begin();
  loadSettings();

  if (serverUrl.isEmpty() || !hasStoredWifi()) runSetupPortal();  // does not return

  logReady = LittleFS.begin(true);  // the wake log (formats the data partition on first use)

  // Everything the X4 shows is kept on its SD card.
  if (!SdMan.begin() || !SdMan.ready()) {
    appendLog("no SD card: sleeping 6 h");
    messageScreen("Insert an SD card", "inkdash keeps every dashboard on it,", "so the X4 can show them without WiFi.",
                  "Any card works; it uses a folder", "named inkdash.");
    goToSleep(6 * 3600);  // or the power button, once the card is in
  }
  SdMan.mkdir(SD_ROOT);

  // Nearly empty: show an empty battery once and check again every few hours.
  const uint16_t bat = batteryPercent();
  if (bat > 0 && (st.lowBattery ? bat < BATTERY_OK_AGAIN : bat <= LOW_BATTERY)) {
    if (!st.lowBattery) {
      drawLowBattery();
      appendLog(String("battery low (") + bat + "%): sleeping, no syncs until it is charged");
      sayGoodbye(bat);
    }
    st.lowBattery = true;
    goToSleep(LOW_BATTERY_CHECK_S);
  }
  st.lowBattery = false;
  loadDashInfo();
  if (cause == ESP_SLEEP_WAKEUP_UNDEFINED) {
    static const char* const WHY[] = {"unknown", "power on", "external pin", "software restart", "crash",
                                      "interrupt watchdog", "task watchdog", "watchdog", "deep sleep",
                                      "low voltage (brownout)", "SDIO", "USB", "JTAG"};
    appendLog(String("started: ") + (reset < sizeof WHY / sizeof *WHY ? WHY[reset] : "other") +
              (unexpected && lastStage[0] ? String(" while ") + lastStage : String()) + ", firmware " + FW_VERSION +
              ", battery " + batteryPercent() + "%");
    if (!unexpected && !keep && nowEpoch()) {  // what the day has on now, not the first dashboard
      uint8_t d;
      int16_t k;
      planTarget(nowEpoch(), d, k);
      st.dash = d, st.item = k;
    }
  }

  if (unexpected) {
    // a crash during a sync counts as a failed sync: retried later, not on every wake
    if (!strncmp(lastStage, "sync", 4) || !strcmp(lastStage, "timed sync")) {
      retrySync();
    }
    offlineRefresh();
  } else if (updated) {
    syncWhy = "after the update";
    bool awake = updated == 2;
    if (awake) {
      liveBadge = Status::Awake;
      sideLive = true;
      if (syncAndShow(EInkDisplay::HALF_REFRESH, true) == SyncResult::NoServer)
        showFrame(st.curKey, EInkDisplay::HALF_REFRESH);
    } else {
      awake = scheduledRefresh();
    }
    syncWhy = nullptr;
    if (awake) {
      interactive(false);
      wakeNote = "awake (button)";
    }
  } else if (cause == ESP_SLEEP_WAKEUP_TIMER) {
    const uint32_t now = nowEpoch();
    if (!now || !st.nextSyncAt || now + 60 >= st.nextSyncAt) {
      if (scheduledRefresh()) {  // POWER during the sync
        interactive(false);
        wakeNote = "awake (button)";
      }
    } else {
      offlineRefresh();
    }
  } else {
    if (!st.onScreenIsDash) {
      liveBadge = Status::Awake;
      if (!showItem(st.dash, dashes[st.dash < MAX_DASH ? st.dash : 0].present ? st.item : 0,
                    EInkDisplay::HALF_REFRESH, Status::Awake, false) && !showFrame(st.curKey, EInkDisplay::HALF_REFRESH)) {
        // nothing yet: interactive() runs the first sync
      }
    }
    interactive(cause == ESP_SLEEP_WAKEUP_GPIO || cause == ESP_SLEEP_WAKEUP_UNDEFINED);
    wakeNote = "awake (button)";
  }

  const uint32_t sleepS = secondsToNextWake();
  if (wakeNote.length()) appendLog(wakeNote + ": next wake in " + String((sleepS + 30) / 60) + " min, " + powerNote());
  goToSleep(sleepS);
}

void loop() {}
