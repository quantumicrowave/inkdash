// inkdash — Xteink X4 dashboard client.
//
// The device does three things: keep WiFi credentials and a server address,
// fetch finished 800x480 1-bit frames from the server, and sleep. Everything
// about what a dashboard shows lives on the server, so layouts and data
// sources change without reflashing.
//
// Orientation comes from the server (device.orientation, default landscape with
// the buttons on the right). Front buttons are numbered in reading order: top to
// bottom in landscape, left to right in portrait.
//   front 1..4   show dashboard slot 1..4 (press the current one again to refresh)
//   side buttons previous / next page inside the current dashboard
//   power short  go back to sleep now
//   power hold   device menu (WiFi setup, refresh, info, power off)
// From deep sleep only the power button can wake the device (the front and
// side buttons sit on resistor-ladder ADC pins that cannot wake the ESP32-C3),
// so: press power, then navigate. The device stays awake for
// INTERACTIVE_TIMEOUT_MS after the last press, then sleeps.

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
#include <PowerManager.h>
#include <Preferences.h>
#include <SPI.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <WiFiManager.h>
#include <XteinkDetect.h>
#include <driver/gpio.h>
#include <esp_sleep.h>
#include <esp_wifi.h>
#include <qrcode.h>

#include "FbGfx.h"

#ifndef FW_VERSION
#define FW_VERSION "1.6.0"
#endif
// The server reads this marker out of an uploaded firmware.bin to learn its
// version, so OTA never needs a hand-typed version number.
static const char INKDASH_FW_MARKER[] = "INKDASH_FW_VERSION=" FW_VERSION ";";

// ---- tuning ---------------------------------------------------------------
static constexpr uint32_t FRAME_BYTES = 800 / 8 * 480;  // 48000: one 1-bit plane
static constexpr uint32_t GRAY_FRAME_BYTES = 3 * FRAME_BYTES;  // B/W base + LSB + MSB planes (4 grays)
static constexpr uint32_t QUICK_FRAME_BYTES = 4 * FRAME_BYTES;  // + a dithered 1-bit plane for quick browsing
static constexpr uint8_t SLOTS = 4;        // front buttons
static constexpr uint8_t CACHE_SLOTS = 5;  // + one for a scheduled dashboard that has no button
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
  uint8_t slot;  // dashboard on screen: 0-3 = front button, 4 = scheduled (no button)
  uint8_t slotCount;
  int16_t page[CACHE_SLOTS];
  char etag[CACHE_SLOTS][40];
  char names[SLOTS][24];  // dashboard names per button, for the status line
  bool grayOnScreen;
  Status status;          // what the status badge in the top corner currently shows
  char statusText[28];
  char lastResult[28];    // outcome of the last fetch, for the info screen
  bool serverOk;          // the server answered the last request
  bool quickOnScreen;     // a frame is showing in quick black and white, 4 grays still to come
  uint8_t grayDelayS;     // idle seconds before a quick frame turns 4-gray (0: always gray)
  char uiUrl[96];         // where the web UI is (the X4 may use a LAN port that only serves it)
  bool lowBattery;        // the low-battery screen is showing
  uint32_t sleepS;
  uint8_t sinceFull;
  uint8_t failures;
  uint8_t wifiChannel;
  uint8_t wifiBssid[6];
  bool onScreenIsDash;  // false when a menu/error screen is showing
};
static constexpr uint32_t RTC_MAGIC = 0x1D4A5D06;
RTC_DATA_ATTR RtcState st;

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
  st.slotCount = SLOTS;
  st.sleepS = DEFAULT_SLEEP_S;
  st.grayDelayS = 3;
}

static String cachePath(uint8_t slot) { return String("/slot") + slot + ".bin"; }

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

static bool readPlane(File& f, uint8_t plane, uint8_t* dst) {
  return f.seek(static_cast<uint32_t>(plane) * FRAME_BYTES) && f.read(dst, FRAME_BYTES) == FRAME_BYTES;
}

// ---- status badge ---------------------------------------------------------------
// A small pill in the top-right corner (as held) says whether the X4 is asleep,
// awake or loading. After a 4-gray frame the panel can't do a partial update
// without losing the grays, so the badge is drawn into all three planes of the
// frame and shown with the redraw that happens anyway; only black-and-white
// frames get a quick windowed update.
static Status liveBadge = Status::Asleep;  // badge for frames drawn by the next fetch
static String liveText;

static void drawBadgeInto(Status s, const String& label) {
  if (s == Status::None) return;
  gfx.setRotation(gfxRotation());
  gfx.setFont(&FreeSans9pt7b);
  gfx.setTextColor(1);
  // the icon says asleep / awake / busy by itself; only problems get words
  const String text = s == Status::Offline ? label : String();
  int16_t bx = 0, by = 0;
  uint16_t bw = 0, bh = 0;
  if (text.length()) gfx.getTextBounds(text.c_str(), 0, 0, &bx, &by, &bw, &bh);
  const int16_t w = 26 + (text.length() ? bw + 8 : 0), h = 20;
  const int16_t x = gfx.width() - w - 2, y = 1;
  gfx.fillRoundRect(x, y, w, h, 7, 0);  // white
  gfx.drawRoundRect(x, y, w, h, 7, 1);
  const int16_t cx = x + w - 13, cy = y + h / 2;
  switch (s) {
    case Status::Asleep:  // crescent moon
      gfx.fillCircle(cx, cy, 6, 1);
      gfx.fillCircle(cx + 3, cy - 2, 5, 0);
      break;
    case Status::Awake:  // open eye
      gfx.drawCircle(cx, cy, 6, 1);
      gfx.fillCircle(cx, cy, 2, 1);
      break;
    case Status::Loading:  // three dots
      for (int k = -1; k <= 1; k++) gfx.fillCircle(cx + k * 5, cy, 2, 1);
      break;
    case Status::Offline:  // cross
      gfx.drawLine(cx - 5, cy - 5, cx + 5, cy + 5, 1);
      gfx.drawLine(cx - 5, cy + 5, cx + 5, cy - 5, 1);
      break;
    default:
      break;
  }
  if (text.length()) {
    gfx.setCursor(x + 9 - bx, y + 15);
    gfx.print(text);
  }
}

static void noteStatus(Status s, const String& text) {
  st.status = s;
  strlcpy(st.statusText, text.c_str(), sizeof(st.statusText));
}

// Shows a cached frame with a status badge. 1-bit frames are one plane; 4-gray
// frames carry a B/W plane plus the absolute LSB/MSB planes (black 00, dark 01,
// light 10, white 11), pushed through the framebuffer one plane at a time so no
// extra RAM is needed. The badge is white pixels with black ink, which is the
// same bit pattern in every plane.
static uint32_t quickShownAt = 0;  // when the quick frame went up

// Quick mode (button presses while browsing): a 4-gray frame is shown as its dithered
// 1-bit plane with a fast refresh, and turns 4-gray once the buttons rest.
static bool showCached(uint8_t slot, EInkDisplay::RefreshMode mode, Status badge, const String& text,
                       bool quick = false) {
  File f = LittleFS.open(cachePath(slot), "r");
  if (!f) return false;
  const size_t size = f.size();
  uint8_t* fb = display.getFrameBuffer();
  if (size != FRAME_BYTES && size != GRAY_FRAME_BYTES && size != QUICK_FRAME_BYTES) {
    f.close();
    return false;
  }
  if (quick && size >= GRAY_FRAME_BYTES && st.grayDelayS > 0) {
    const bool ok = readPlane(f, size == QUICK_FRAME_BYTES ? 3 : 0, fb);
    f.close();
    if (!ok) return false;
    drawBadgeInto(badge, text);
    refresh(EInkDisplay::FAST_REFRESH);
    st.onScreenIsDash = true;
    st.grayOnScreen = false;
    st.quickOnScreen = true;
    quickShownAt = millis();
    noteStatus(badge, text);
    return true;
  }
  st.quickOnScreen = false;
  if (!readPlane(f, 0, fb)) {
    f.close();
    return false;
  }
  drawBadgeInto(badge, text);
  bool shown = false;
  if (size >= GRAY_FRAME_BYTES && display.grayscaleCapabilities(freeink::GrayscaleMode::Absolute).supported() &&
      display.displayGrayscaleBase(freeink::GrayscaleMode::Absolute)) {
    // SSD1677 shows nothing yet (one combined activation); UC8179 conditions with the B/W base.
    if (readPlane(f, 1, fb)) {
      drawBadgeInto(badge, text);
      display.copyGrayscaleLsbBuffers(fb);
      if (readPlane(f, 2, fb)) {
        drawBadgeInto(badge, text);
        display.copyGrayscaleMsbBuffers(fb);
        display.displayGrayBuffer();
        shown = true;
      }
    }
    // Restore the B/W baseline in controller RAM and the framebuffer (also cancels
    // an incomplete pass), so the next ordinary refresh starts from a known image.
    readPlane(f, 0, fb);
    drawBadgeInto(badge, text);
    display.cleanupGrayscaleBuffers(shown ? fb : nullptr);
  }
  f.close();
  if (!shown) refresh(mode);  // 1-bit frame, or the panel can't do 4 grays: show the B/W plane
  st.onScreenIsDash = true;
  st.grayOnScreen = shown;
  noteStatus(badge, text);
  return true;
}

static bool showCached(uint8_t slot, EInkDisplay::RefreshMode mode, bool quick = false) {
  return showCached(slot, mode, liveBadge, liveText, quick);
}

static constexpr int16_t STATUS_W = 300, STATUS_H = 22;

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

// Changes the badge on the dashboard that is on screen.
static void drawStatus(Status s, const String& label = String()) {
  const String text = s == Status::Offline ? label : String();  // the icon says the rest
  liveBadge = s;
  liveText = text;
  if (!st.onScreenIsDash) return;
  if (s == st.status && text == st.statusText) return;
  if (st.grayOnScreen) {
    showCached(st.slot, EInkDisplay::HALF_REFRESH, s, text);  // full redraw with the new badge
    return;
  }
  // 1-bit frame: restore the corner from the cached frame, draw the badge, update just that window
  gfx.setRotation(gfxRotation());
  const int16_t lx = gfx.width() - STATUS_W;
  File f = LittleFS.open(cachePath(st.slot), "r");
  const uint8_t plane = st.quickOnScreen && f && f.size() == QUICK_FRAME_BYTES ? 3 : 0;
  if (!f || !readPlane(f, plane, display.getFrameBuffer())) {
    if (f) f.close();
    return;
  }
  f.close();
  drawBadgeInto(s, text);
  uint16_t x, y, w, h;
  physicalRect(lx, 0, STATUS_W, STATUS_H, x, y, w, h);
  display.displayWindow(x, y, w, h);
  noteStatus(s, text);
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

static String slotName(uint8_t slot) {
  if (slot < SLOTS && st.names[slot][0]) return String(st.names[slot]);
  return slot < SLOTS ? String("Dashboard ") + (slot + 1) : String("Scheduled");
}

static void parseSlotNames(const String& hdr) {
  // "Today|Reading|..." with %XX escapes
  uint8_t i = 0;
  String cur;
  for (size_t k = 0; k <= hdr.length() && i < SLOTS; k++) {
    const char c = k < hdr.length() ? hdr[k] : '|';
    if (c == '|') {
      strlcpy(st.names[i++], cur.c_str(), sizeof(st.names[0]));
      cur = "";
    } else if (c == '%' && k + 2 < hdr.length()) {
      cur += static_cast<char>(strtol(hdr.substring(k + 1, k + 3).c_str(), nullptr, 16));
      k += 2;
    } else {
      cur += c;
    }
  }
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
  while (WiFi.status() != WL_CONNECTED && millis() - start < WIFI_TIMEOUT_MS) delay(50);
  if (WiFi.status() != WL_CONNECTED && st.wifiChannel) {
    // Router moved channel or AP changed: forget the hint and do a normal scan.
    st.wifiChannel = 0;
    WiFi.disconnect();
    WiFi.begin();
    const uint32_t s2 = millis();
    while (WiFi.status() != WL_CONNECTED && millis() - s2 < WIFI_TIMEOUT_MS) delay(50);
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

enum class FetchResult { Updated, Unchanged, Failed };

static void maybeUpdateFirmware(const String& advertised, bool manual = false) {
  if (advertised.isEmpty() || advertised == FW_VERSION) return;
  if (!manual && batteryPercent() < 30) return;
  // Try each advertised version once; a broken image must not cause a boot loop.
  prefs.begin("inkdash", false);
  const String tried = prefs.getString("ota_tried", "");
  if (tried == advertised && !manual) {
    prefs.end();
    return;
  }
  prefs.putString("ota_tried", advertised);
  prefs.end();
  messageScreen("Updating", ("Firmware " + advertised).c_str(), "Do not turn off");
  WiFiClient* client = makeClient();
  httpUpdate.rebootOnUpdate(true);
  const String url = serverUrl + "/api/device/firmware?token=" + deviceToken;
  const auto r = httpUpdate.update(*client, url);
  delete client;
  if (r == HTTP_UPDATE_FAILED) {
    messageScreen("Update failed", httpUpdate.getLastErrorString().c_str(), "Continuing with", FW_VERSION);
    delay(3000);
  }
}

static FetchResult fetchFrame(uint8_t slot, bool userInitiated, EInkDisplay::RefreshMode mode,
                              bool redirected = false) {
  if (serverUrl.isEmpty()) return FetchResult::Failed;
  WiFiClient* client = makeClient();
  HTTPClient http;
  String url = serverUrl + "/api/device/frame?slot=" + slot + "&page=" + st.page[slot] + "&bat=" + batteryPercent() +
               "&mv=" + batteryMv() + "&rssi=" + WiFi.RSSI() + "&fw=" FW_VERSION + "&fmt=gray4q&wake=" +
               (userInitiated ? "button" : "timer");
  if (!http.begin(*client, url)) {
    delete client;
    return FetchResult::Failed;
  }
  http.setTimeout(20000);
  http.setReuse(false);
  http.addHeader("Authorization", "Bearer " + deviceToken);
  const bool haveCache = LittleFS.exists(cachePath(slot));
  if (st.etag[slot][0] && haveCache) http.addHeader("If-None-Match", st.etag[slot]);
  static const char* hdrs[] = {"ETag",      "X-Sleep",       "X-Slot-Count", "X-Page",       "X-Refresh",
                               "X-Firmware", "X-Orientation", "X-Slot",       "X-Slot-Names", "Location",
                               "X-Gray-Delay", "X-UI-URL"};
  http.collectHeaders(hdrs, 12);

  const int code = http.GET();
  FetchResult result = FetchResult::Failed;
  st.serverOk = code == 200 || code == 304;
  if (code == 200) strlcpy(st.lastResult, "OK, updated", sizeof(st.lastResult));
  else if (code == 304) strlcpy(st.lastResult, "OK, up to date", sizeof(st.lastResult));
  else if (code < 0) strlcpy(st.lastResult, "server unreachable", sizeof(st.lastResult));
  else snprintf(st.lastResult, sizeof(st.lastResult), "HTTP %d", code);

  // http:// entered but the server (e.g. SWAG) redirects to https://: switch for good.
  if ((code == 301 || code == 302 || code == 307 || code == 308) && !redirected &&
      http.header("Location").startsWith("https://") && serverUrl.startsWith("http://")) {
    String loc = http.header("Location");
    const int api = loc.indexOf("/api/");
    if (api > 0) {
      serverUrl = loc.substring(0, api);
      saveSettings(serverUrl, deviceToken);
    }
    http.end();
    delete client;
    return api > 0 ? fetchFrame(slot, userInitiated, mode, true) : FetchResult::Failed;
  }

  uint8_t target = slot;  // the server may answer with another dashboard (schedule, button hold)
  if (code == 200 || code == 304) {
    if (http.hasHeader("X-Slot")) target = constrain(http.header("X-Slot").toInt(), 0L, (long)CACHE_SLOTS - 1);
    if (http.hasHeader("X-Slot-Names")) parseSlotNames(http.header("X-Slot-Names"));
    const long sleepS = http.header("X-Sleep").toInt();
    if (sleepS > 0) st.sleepS = constrain(sleepS, (long)MIN_SLEEP_S, (long)MAX_SLEEP_S);
    const long slots = http.header("X-Slot-Count").toInt();
    if (slots > 0) st.slotCount = min<long>(slots, SLOTS);
    if (http.hasHeader("X-Page")) st.page[target] = http.header("X-Page").toInt();
    setOrientation(http.header("X-Orientation"));
    if (http.hasHeader("X-UI-URL")) strlcpy(st.uiUrl, http.header("X-UI-URL").c_str(), sizeof(st.uiUrl));
    if (http.hasHeader("X-Gray-Delay")) st.grayDelayS = constrain(http.header("X-Gray-Delay").toInt(), 0L, 60L);
    const String hint = http.header("X-Refresh");
    if (hint == "full") mode = EInkDisplay::FULL_REFRESH;
    else if (hint == "half" && mode == EInkDisplay::FAST_REFRESH) mode = EInkDisplay::HALF_REFRESH;
  }

  const int size = http.getSize();
  if (code == 200 && (size == (int)FRAME_BYTES || size == (int)GRAY_FRAME_BYTES || size == (int)QUICK_FRAME_BYTES)) {
    // Download into a temporary file first: a dropped connection never leaves a
    // half-drawn screen or a corrupt cache entry.
    const String tmp = cachePath(target) + ".tmp";
    File f = LittleFS.open(tmp, "w");
    WiFiClient* stream = http.getStreamPtr();
    static uint8_t chunk[2048];
    size_t got = 0;
    uint32_t lastData = millis();
    while (f && got < (size_t)size && millis() - lastData < 10000) {
      const int avail = stream->available();
      if (avail > 0) {
        const size_t n = stream->readBytes(chunk, min<size_t>(min<size_t>(avail, sizeof(chunk)), size - got));
        if (f.write(chunk, n) != n) break;
        got += n;
        lastData = millis();
      } else {
        delay(2);
      }
    }
    if (f) f.close();
    if (got == (size_t)size) {
      LittleFS.remove(cachePath(target));
      LittleFS.rename(tmp, cachePath(target));
      const String etag = http.header("ETag");
      strlcpy(st.etag[target], etag.c_str(), sizeof(st.etag[target]));
      st.slot = target;
      if (showCached(target, mode, userInitiated)) result = FetchResult::Updated;
    } else {
      LittleFS.remove(tmp);
    }
  } else if (code == 304) {
    result = FetchResult::Unchanged;
    if (target != st.slot || !st.onScreenIsDash) {  // e.g. the schedule switched to a cached dashboard
      st.slot = target;
      if (showCached(target, mode, userInitiated)) result = FetchResult::Updated;
    }
  } else if (code == 401 || code == 403) {
    messageScreen("Not authorised", "The server rejected this", "device token.", "Hold POWER > WiFi setup", "to change it.");
  }

  const String fw = http.header("X-Firmware");
  http.end();
  delete client;
  if (result != FetchResult::Failed) maybeUpdateFirmware(fw);
  return result;
}

// ---- sleep -----------------------------------------------------------------
[[noreturn]] static void goToSleep(uint32_t seconds) {
  WiFi.disconnect(true);
  WiFi.mode(WIFI_OFF);
  freeink::PowerManager::waitForPowerButtonRelease();
  if (st.quickOnScreen) showCached(st.slot, EInkDisplay::HALF_REFRESH, Status::Asleep, String());  // sleep in 4 grays
  else drawStatus(Status::Asleep);
  display.deepSleep();
  freeink::PowerManager::powerDownRailsForSleep();

  // Keep the battery MOSFET latched on so the RTC timer can wake us. (CrossPoint
  // drives this LOW on sleep, which is a real power-off.)
  gpio_hold_dis(BATTERY_LATCH);
  gpio_set_direction(BATTERY_LATCH, GPIO_MODE_OUTPUT);
  gpio_set_level(BATTERY_LATCH, 1);
  gpio_hold_en(BATTERY_LATCH);

  if (seconds > 0) esp_sleep_enable_timer_wakeup(static_cast<uint64_t>(seconds) * 1000000ULL);
  freeink::PowerManager::armPowerButtonWakeup();
  freeink::PowerManager::deepSleep();
}

[[noreturn]] static void powerOff() {
  messageScreen("Off", "Hold POWER to turn on.");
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
static void drawBattery(int16_t x, int16_t y, uint8_t pct, uint16_t color) {
  gfx.drawRect(x, y, 26, 13, color);
  gfx.fillRect(x + 26, y + 4, 3, 5, color);
  gfx.fillRect(x + 2, y + 2, max(1, 22 * pct / 100), 9, color);
}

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
  WiFiClient* client = makeClient();
  HTTPClient http;
  String body;
  if (http.begin(*client, serverUrl + path)) {
    http.setTimeout(60000);  // the server may be downloading a firmware release
    http.addHeader("Authorization", "Bearer " + deviceToken);
    code = strcmp(method, "POST") == 0 ? http.POST("") : http.GET();
    if (code == 200) body = http.getString();
    http.end();
  }
  delete client;
  return body;
}

enum MenuItem : uint8_t { M_CONNECT, M_ORIENT, M_COLORS, M_REFRESH, M_UPDATE, M_WEBUI, M_WIFI, M_RESTART, M_OFF, M_COUNT };
static const char* const MENU_LABELS[M_COUNT] = {"Connection", "Orientation", "Colours",  "Refresh every", "Firmware",
                                                 "Web UI",     "WiFi setup",  "Restart",  "Power off"};
// section headings shown above these items
static const char* menuSection(uint8_t i) {
  return i == M_CONNECT ? "CONNECTION" : i == M_ORIENT ? "DISPLAY" : i == M_UPDATE ? "SYSTEM" : nullptr;
}
static const char* const ORIENTS[4] = {"landscape", "landscape_flipped", "portrait", "portrait_flipped"};
static const char* const ORIENT_NAMES[4] = {"Landscape", "Landscape, flipped", "Portrait", "Portrait, flipped"};
static const uint16_t REFRESH_CHOICES[] = {10, 15, 30, 60, 120, 240};

struct MenuState {
  uint8_t sel = 0;
  bool haveSettings = false;
  String colors, refresh, offered, server, quiet;
  String note;
  String installable;  // a firmware version ready to install after "Check for updates"
};
static MenuState menu;

static void loadServerSettings() {
  int code;
  const String b = deviceApi("GET", "/api/device/settings", code);
  st.serverOk = code == 200;
  if (code != 200) return;
  menu.haveSettings = true;
  menu.colors = kvGet(b, "colors");
  menu.refresh = kvGet(b, "refresh");
  menu.offered = kvGet(b, "offered");
  menu.server = kvGet(b, "server");
  menu.quiet = kvGet(b, "quiet");
  setOrientation(kvGet(b, "orientation"));
}

static String connectionValue() {
  if (WiFi.status() != WL_CONNECTED) return "offline";
  return st.serverOk ? "online" : "no server";
}

static String menuValue(uint8_t i) {
  switch (i) {
    case M_CONNECT:
      return connectionValue();
    case M_ORIENT:
      for (uint8_t k = 0; k < 4; k++)
        if (orientation == ORIENTS[k]) return ORIENT_NAMES[k];
      return orientation;
    case M_COLORS:
      return !menu.haveSettings ? "-" : menu.colors == "2" ? "Black & white" : "4 grays";
    case M_REFRESH:
      return menu.haveSettings ? menu.refresh + " min" : "-";
    case M_UPDATE:
      return menu.installable.length() ? "install " + menu.installable : String(FW_VERSION);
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
  drawBattery(right - 48, top + 18, batteryPercent(), 1);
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
  const int16_t dw = right - dx - 16;
  if (twoCol) gfx.drawFastVLine(left + listW + 2, top + 60, y - top - 64, 1);
  gfx.setFont(&FreeSans9pt7b);
  auto line = [&](const String& s) {
    if (dy > bottom - 8) return;
    gfx.setCursor(dx, dy);
    gfx.print(s.length() > 36 ? s.substring(0, 35) + ".." : s);
    dy += 22;
  };
  auto heading = [&](const char* s) {
    gfx.setFont(&FreeSansBold9pt7b);
    line(s);
    gfx.setFont(&FreeSans9pt7b);
  };
  switch (menu.sel) {
    case M_CONNECT:
      heading("WiFi");
      if (WiFi.status() == WL_CONNECTED) {
        line(WiFi.SSID() + "  (" + WiFi.RSSI() + " dBm)");
        line(WiFi.localIP().toString());
      } else {
        line(storedSsid().length() ? storedSsid() + ": not connected" : String("No network saved"));
      }
      dy += 6;
      heading("Server");
      line(serverUrl.length() ? serverUrl : String("not set"));
      line(String("Last fetch: ") + (st.lastResult[0] ? st.lastResult : "-"));
      line("Refreshes every " + String(st.sleepS / 60) + " min");
      dy += 6;
      line("Select reconnects and fetches.");
      break;
    case M_ORIENT:
    case M_COLORS:
    case M_REFRESH:
      line(menu.haveSettings ? "Select changes it. It's saved on" : "Needs the server: Connection first.");
      if (menu.haveSettings) line("the server, like the web UI's Settings.");
      if (menu.sel == M_COLORS) line("Black & white reacts faster.");
      if (menu.sel == M_REFRESH && menu.quiet.length()) line("Quiet hours: " + menu.quiet);
      break;
    case M_UPDATE:
      line(String("This X4 runs ") + FW_VERSION);
      if (menu.server.length()) line("Server: inkdash " + menu.server);
      if (menu.offered.length()) line("Offered: " + menu.offered);
      dy += 6;
      line(menu.installable.length() ? "Select installs it now." : "Select checks GitHub for a release.");
      break;
    case M_WEBUI: {
      const String ui = st.uiUrl[0] ? String(st.uiUrl) : serverUrl;
      if (ui.length() && dw >= 140) {
        const int16_t q = min<int16_t>(160, dw);
        drawQr(ui, dx, dy - 12, q);
        dy += q + 6;
      }
      line(ui.length() ? ui : String("Server not set"));
      break;
    }
    case M_WIFI:
      line("Opens the inkdash-setup network");
      line("to change WiFi, server or token.");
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

static bool saveDeviceSetting(const String& query) {
  int code;
  const String b = deviceApi("POST", "/api/device/settings?" + query, code);
  st.serverOk = code == 200;
  if (code != 200) {
    menu.note = "Couldn't save: no server.";
    return false;
  }
  menu.colors = kvGet(b, "colors");
  menu.refresh = kvGet(b, "refresh");
  setOrientation(kvGet(b, "orientation"));
  memset(st.etag, 0, sizeof(st.etag));  // the next frame must be fetched in full
  menu.note = "Saved.";
  return true;
}

// Connects (or reconnects) to the saved WiFi and fetches the dashboard. True when
// the fresh dashboard is on screen.
static bool connectNow() {
  menu.note = "Connecting...";
  drawMenu();
  WiFi.disconnect();
  st.wifiChannel = 0;  // full scan, in case the router changed
  if (!wifiConnect(true)) {
    menu.note = "No WiFi. Try WiFi setup.";
    return false;
  }
  rememberWifi();
  loadServerSettings();
  memset(st.etag, 0, sizeof(st.etag));
  liveBadge = Status::Awake;
  liveText = "";
  if (fetchFrame(st.slot, true, EInkDisplay::HALF_REFRESH) == FetchResult::Failed) {
    menu.note = "WiFi works; the server doesn't answer.";
    return false;
  }
  return true;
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
    maybeUpdateFirmware(menu.installable, true);  // reboots on success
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
  menu.note = "";
  menu.installable = "";
  if (WiFi.status() == WL_CONNECTED) loadServerSettings();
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
      redraw = true;
    }
    if (input.wasPressed(down) || input.wasPressed(nextPageButton())) {
      menu.sel = (menu.sel + 1) % M_COUNT;
      menu.note = "";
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
      switch (menu.sel) {
        case M_CONNECT:
          if (connectNow()) return false;
          break;
        case M_UPDATE:
          checkForUpdates();
          break;
        case M_ORIENT: {
          uint8_t k = 0;
          while (k < 4 && orientation != ORIENTS[k]) k++;
          if (menu.haveSettings) saveDeviceSetting(String("orientation=") + ORIENTS[(k + 1) % 4]);
          else menu.note = "Connect first.";
          break;
        }
        case M_COLORS:
          if (menu.haveSettings) saveDeviceSetting(menu.colors == "2" ? "colors=4" : "colors=2");
          else menu.note = "Connect first.";
          break;
        case M_REFRESH: {
          if (!menu.haveSettings) {
            menu.note = "Connect first.";
            break;
          }
          const long cur = menu.refresh.toInt();
          uint16_t next = REFRESH_CHOICES[0];
          for (uint16_t c : REFRESH_CHOICES)
            if (c > cur) {
              next = c;
              break;
            }
          saveDeviceSetting(String("refresh=") + next);
          break;
        }
        case M_WIFI:
          runSetupPortal();
          break;
        case M_WEBUI:
          break;
        case M_RESTART:
          messageScreen("Restarting", "");
          ESP.restart();
          break;
        case M_OFF:
          powerOff();
      }
    }
    if (input.wasAnyPressed()) last = millis();
    if (redraw) drawMenu();
    delay(10);
  }
  if (sleep) return true;
  if (!showCached(st.slot, EInkDisplay::HALF_REFRESH)) {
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
static void scheduledRefresh() {
  liveBadge = Status::Asleep;  // the new frame goes on screen with the moon: we sleep right after
  liveText = "";
  if (!wifiConnect(true)) {
    st.failures = min<uint8_t>(st.failures + 1, 6);
    return;
  }
  rememberWifi();
  st.sinceFull++;
  const auto mode = st.sinceFull >= FULL_REFRESH_EVERY || !st.onScreenIsDash ? EInkDisplay::FULL_REFRESH
                                                                              : EInkDisplay::HALF_REFRESH;
  const FetchResult r = fetchFrame(st.slot, false, mode);
  if (r == FetchResult::Updated && mode == EInkDisplay::FULL_REFRESH) st.sinceFull = 0;
  st.failures = r == FetchResult::Failed ? min<uint8_t>(st.failures + 1, 6) : 0;
}

static void interactive(bool wokeByPower) {
  // Connect in the background while the user looks at the screen.
  wifiConnect(false);

  // The press that woke us is still in progress: a long hold opens the menu.
  if (wokeByPower) {
    const uint32_t t0 = millis();
    bool menu = false;
    while (input.isPowerButtonPhysicallyPressed()) {
      if (millis() - t0 > LONG_PRESS_MS) {
        menu = true;
        break;
      }
      delay(10);
    }
    if (menu) {
      const bool sleep = runMenu();
      freeink::PowerManager::waitForPowerButtonRelease();
      if (sleep) return;
    }
  }
  input.update();
  // No redraw yet: on a 4-gray frame any change of the corner is a full refresh, which
  // would hold up the buttons. The badge changes with the first new frame; only if
  // WiFi is slow does a "busy" badge appear after a moment.
  const uint32_t wokeAt = millis();
  bool busyShown = false;

  bool pendingFetch = true;  // the user woke the device: show fresh data
  String label = "awake";     // badge text once the fetch is done
  uint32_t lastActivity = millis();
  uint32_t powerDownAt = 0;
  bool powerLongHandled = false;
  bool wifiRemembered = false;
  uint8_t front[SLOTS];

  while (millis() - lastActivity < INTERACTIVE_TIMEOUT_MS) {
    input.update();
    frontButtons(front);  // orientation can change after a fetch

    for (uint8_t i = 0; i < SLOTS; i++) {
      if (!input.wasPressed(front[i])) continue;
      lastActivity = millis();
      const bool online = WiFi.status() == WL_CONNECTED;
      if (i != st.slot) {
        // the saved copy at once, badge already saying where we are; fresh data follows
        st.slot = i;
        st.page[i] = 0;
        if (!showCached(i, EInkDisplay::FAST_REFRESH, online ? Status::Awake : Status::Loading,
                        online ? "awake" : "connecting", true)) {
          drawStatus(Status::Loading, "loading");
        }
      } else {
        drawStatus(Status::Loading, "refreshing");
      }
      pendingFetch = true;
    }
    if (input.wasPressed(prevPageButton())) {
      st.page[st.slot]--;
      pendingFetch = true;
      lastActivity = millis();
    }
    if (input.wasPressed(nextPageButton())) {
      st.page[st.slot]++;
      pendingFetch = true;
      lastActivity = millis();
    }

    // Power: a short press opens the menu, a long press sleeps.
    if (input.wasPressed(InputManager::BTN_POWER)) {
      powerDownAt = millis();
      powerLongHandled = false;
    }
    if (powerDownAt && input.isPressed(InputManager::BTN_POWER) && !powerLongHandled &&
        millis() - powerDownAt > LONG_PRESS_MS) {
      return;  // long press: sleep (goToSleep waits for the release)
    }
    if (input.wasReleased(InputManager::BTN_POWER) && powerDownAt) {
      powerDownAt = 0;
      if (runMenu()) return;
      freeink::PowerManager::waitForPowerButtonRelease();
      input.update();
      lastActivity = millis();
    }

    if (pendingFetch && WiFi.status() == WL_CONNECTED) {
      if (!wifiRemembered) {
        rememberWifi();
        wifiRemembered = true;
      }
      pendingFetch = false;
      liveBadge = Status::Awake;  // new frames arrive with the awake badge
      liveText = label;
      const FetchResult r = fetchFrame(st.slot, true, EInkDisplay::FAST_REFRESH);
      st.sinceFull++;
      if (r == FetchResult::Failed) drawStatus(Status::Offline, "no server");  // WiFi works, the server doesn't
      else drawStatus(Status::Awake, label);  // no-op when the new frame already carries it
    }
    // Browsing done: the frame shown in quick black and white gets its 4 grays.
    if (st.quickOnScreen && !pendingFetch && millis() - lastActivity > st.grayDelayS * 1000UL &&
        millis() - quickShownAt > st.grayDelayS * 1000UL) {
      showCached(st.slot, EInkDisplay::HALF_REFRESH);
    }
    if (pendingFetch && !busyShown && WiFi.status() != WL_CONNECTED && millis() - wokeAt > 1500) {
      busyShown = true;
      drawStatus(Status::Loading);  // still connecting: say we're awake and busy
    }
    if (pendingFetch && millis() - lastActivity > WIFI_TIMEOUT_MS && WiFi.status() != WL_CONNECTED) {
      pendingFetch = false;
      drawStatus(Status::Offline, "no WiFi");
    }
    delay(10);
  }
}

// ---- entry ----------------------------------------------------------------------
void setup() {
  BoardConfig::holdPowerRails();
  Serial.begin(115200);
  Serial.println(INKDASH_FW_MARKER);  // also keeps the marker in the binary

  const esp_sleep_wakeup_cause_t cause = esp_sleep_get_wakeup_cause();
  if (st.magic != RTC_MAGIC || cause == ESP_SLEEP_WAKEUP_UNDEFINED) {
    // Cold boot keeps the cache but forgets etags so the first fetch repaints.
    const uint8_t slot = st.magic == RTC_MAGIC ? st.slot : 0;
    resetState();
    st.slot = slot;
  }

  freeink::applyXteinkDisplayController();  // SSD1677 or the newer UC8179 panel
  SPI.begin(EPD_SCLK, SPI_MISO, EPD_MOSI, EPD_CS);
  input.begin();
  display.begin();
  LittleFS.begin(true, "/littlefs", 10, "spiffs");
  loadSettings();

  if (serverUrl.isEmpty() || !hasStoredWifi()) runSetupPortal();  // does not return

  // Nearly empty: show an empty battery once and check again every few hours.
  const uint16_t bat = batteryPercent();
  if (bat > 0 && (st.lowBattery ? bat < BATTERY_OK_AGAIN : bat <= LOW_BATTERY)) {
    if (!st.lowBattery) drawLowBattery();
    st.lowBattery = true;
    goToSleep(LOW_BATTERY_CHECK_S);
  }
  st.lowBattery = false;

  if (cause == ESP_SLEEP_WAKEUP_TIMER) {
    scheduledRefresh();
  } else {
    if (!st.onScreenIsDash) showCached(st.slot, EInkDisplay::HALF_REFRESH);
    interactive(cause == ESP_SLEEP_WAKEUP_GPIO || cause == ESP_SLEEP_WAKEUP_UNDEFINED);
  }

  // Back off on repeated failures (no WiFi, server down): 1x, 2x, 4x ... capped.
  uint32_t sleepS = st.sleepS << min<uint8_t>(st.failures, 3);
  goToSleep(constrain(sleepS, MIN_SLEEP_S, MAX_SLEEP_S));
}

void loop() {}
