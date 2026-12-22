#pragma once
// What the X4 remembers through sleep and restarts, and what it knows of each dashboard.
#include <Arduino.h>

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
};

static constexpr uint8_t MAX_DASH = 12;
static_assert(sizeof(RtcState::pickAt) / sizeof(uint32_t) == MAX_DASH, "one pick per dashboard");
struct DashInfo {
  bool present = false;
  uint16_t count = 0, current = 0;
  char left[10] = "previous", right[10] = "next";  // previous | next | hide | review | -
  bool full = false;  // the dashboard asks for full refreshes (photos)
  char done[17] = "";  // the Daily Review: the screen after its last highlight
  bool sticky = false;  // stays where it's left on the X4 until the plan moves it on
};

// A part of the day, for the menu's Schedule.
struct Part {
  uint32_t a, z;                 // epoch seconds
  String day, span, name, what;  // "Tuesday 22 December", "06:00-09:00", rotation, its dashboards
};
