#pragma once
// What to show and when to wake: the plan the server sends, a dashboard picked on the X4, the
// items hidden on it, a finished review. Only decisions, no hardware, so tests/test_plan.cpp
// runs it on a computer. Included once, by main.cpp and by the test, which both provide the
// functions declared below.
#include <algorithm>
#include <vector>

#include "state.h"

extern RtcState st;
static uint32_t nowEpoch();
static bool itemKey(uint8_t n, uint16_t k, char out[17]);  // the key of an item, from the SD card

static constexpr uint32_t DEFAULT_SLEEP_S = 1800;
static constexpr uint32_t MIN_SLEEP_S = 60;
static constexpr uint32_t MAX_SLEEP_S = 24 * 3600;

static DashInfo dashes[MAX_DASH];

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
static bool planOld = false;  // the server wrote the schedule in another version's format
static std::vector<Part> planR;  // the parts of the day, for the menu's Schedule
static std::vector<uint64_t> hiddenKeys;  // sorted
static uint64_t keyValue(const char* k) { return strtoull(k, nullptr, 16); }

static void clearPlan() {
  planC.clear(), planW.clear(), planV.clear(), planR.clear();
  planOld = false;
}

static void readPlanLine(char* line) {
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
    if (sscanf(line + 2, "%u %u %n", &a, &za, &at) != 2 || !at) return;
    line[strcspn(line, "\r\n")] = 0;
    String f4[4];
    const char* q = line + 2 + at;
    int bars = 0;
    for (const char* c = q; *c; c++) bars += *c == '|';
    if (bars != 3) {  // not this version's: nothing readable to show
      planOld = true;
      return;
    }
    for (int i = 0; i < 4 && q; i++) {
      const char* bar = i < 3 ? strchr(q, '|') : nullptr;
      f4[i] = bar ? String(q).substring(0, bar - q) : String(q);
      q = bar ? bar + 1 : nullptr;
    }
    planR.push_back({a, za, f4[0], f4[1], f4[2], f4[3]});
  }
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

// "Review complete", the screen after the last highlight.
static bool isDone(uint8_t n, int16_t k) { return n < MAX_DASH && dashes[n].done[0] && k == dashes[n].count; }

static bool holdActive(uint32_t now) {
  if (st.chosenDash >= 0 && isDone(st.chosenDash, st.chosenItem)) return false;  // nothing left to look at
  return st.chosenDash >= 0 && st.chosenAt && now >= st.chosenAt && now - st.chosenAt < st.holdS;
}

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
  const uint32_t now = nowEpoch();
  char key[17];
  for (uint16_t i = 0; i < d.count; i++) {
    const int16_t c = ((k + dir * (int)i) % d.count + d.count) % d.count;
    if (itemKeyAt(n, c, now, key) && !isHidden(key)) return c;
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
  if (isDone(dash, item)) {  // the review is over: on with the day's next dashboard, ahead of its time
    int8_t next = -1;
    uint32_t soonest = UINT32_MAX;
    for (const auto& p : planW)
      if (p.t > now && p.t < soonest && p.n >= 0 && p.n < MAX_DASH && p.n != dash && dashes[p.n].present)
        soonest = p.t, next = p.n;
    if (next >= 0) {
      dash = next;
      item = planCurrent(next, now);
      if (item >= dashes[next].count) item = 0;
    }
  }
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
