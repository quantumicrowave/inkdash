// Runs the X4's decisions (src/plan.h) on a computer.
//   ./test_plan                      the checks below
//   ./test_plan manifest t1 t2 ...   what the X4 shows at those times with this manifest:
//                                    "t dashboard item key seconds-to-next-wake" per line
//                                    (server/tests/test_x4_plan.py compares that with the server)
#include <map>

#include "../src/plan.h"

RtcState st;
static uint32_t clockNow = 0;
static uint32_t nowEpoch() { return clockNow; }
static std::map<int, std::vector<String>> keys;
static bool itemKey(uint8_t n, uint16_t k, char out[17]) {
  if (n >= MAX_DASH || k >= keys[n].size()) return false;
  strlcpy(out, keys[n][k].c_str(), 17);
  return true;
}

static int passed = 0;
#define CHECK(cond, what)                                                  \
  do {                                                                     \
    if (!(cond)) { printf("FAILED line %d: %s\n", __LINE__, what); exit(1); } \
    passed++;                                                              \
  } while (0)

static void reset() {
  memset(&st, 0, sizeof st);
  st.chosenDash = -1;
  st.holdS = 300;
  for (auto& d : dashes) d = DashInfo();
  keys.clear(), hiddenKeys.clear();
  clearPlan();
}
static void dash(int n, int count, const char* left = "previous", const char* right = "next") {
  dashes[n].present = true, dashes[n].count = count;
  strlcpy(dashes[n].left, left, 10), strlcpy(dashes[n].right, right, 10);
  for (int k = 0; k < count; k++) {
    char key[17];
    snprintf(key, sizeof key, "%08x%08x", n + 1, k);
    keys[n].push_back(key);
  }
}
static void plan(std::vector<const char*> lines) {
  for (const char* l : lines) {
    char line[320];
    strlcpy(line, l, sizeof line);
    readPlanLine(line);
  }
}
static void expect(uint32_t t, int d, int k, const char* what) {
  uint8_t dash;
  int16_t item;
  clockNow = t;
  planTarget(t, dash, item);
  if (dash != d || item != k) printf("at %u: dashboard %d item %d, wanted %d %d\n", (unsigned)t, dash, item, d, k);
  CHECK(dash == d && item == k, what);
}

static void checks() {
  // the day moves on by itself, each dashboard at its item
  reset();
  dash(0, 1), dash(1, 5), dash(2, 3);
  plan({"c 1 1000 2", "c 2 1000 0", "w 1000 0", "w 2000 1", "c 1 2000 3", "w 3000 2", "c 2 3000 1", "w 4000 -1"});
  st.nextSyncAt = 9000;
  expect(1500, 0, 0, "the first dashboard");
  CHECK(secondsToNextWake() == 520, "wakes just after the next change");
  expect(2500, 1, 3, "the next, one item on");
  expect(3500, 2, 1, "and the third");
  st.dash = 2, st.item = 1;
  expect(5000, 2, 1, "nothing planned: the screen stays");
  CHECK(secondsToNextWake() == 4020, "then the next wake is the sync");

  // a dashboard picked with a button holds, then the day takes over
  st.chosenDash = 0, st.chosenItem = 0, st.chosenAt = 2100;
  expect(2200, 0, 0, "picked: it stays for the hold");
  CHECK(secondsToNextWake() == 220, "wakes when the hold ends");
  expect(2400, 1, 3, "after the hold, the day");

  // left on another item: it stays there only if it's one that stays, until the plan moves it
  st.pickItem[1] = 4, st.pickAt[1] = 2050;
  expect(2500, 1, 3, "the day's item");
  dashes[1].sticky = true;
  expect(2500, 1, 4, "where it was left");
  plan({"c 1 2600 0"});
  expect(2700, 1, 0, "until the plan moves it on");

  // hidden items are skipped, both ways, and also in frames drawn ahead
  reset();
  dash(0, 4, "hide", "next");
  plan({"w 1000 0", "c 0 1000 1"});
  hiddenKeys = {keyValue(keys[0][1].c_str()), keyValue(keys[0][2].c_str())};
  expect(1500, 0, 3, "hidden ones are skipped");
  CHECK(stepItem(0, 3, 1) == 0 && skipHidden(0, 2, -1) == 0, "by the side buttons too");
  plan({"v 0 3 2000 00000000000000aa"});
  hiddenKeys = {0xaa};
  expect(1500, 0, 1, "today's frame isn't the hidden one");
  clockNow = 2500;
  CHECK(skipHidden(0, 3, 1) == 0, "tomorrow's frame of the same item is");
  char key[17];
  CHECK(itemKeyAt(0, 3, 1999, key) && keys[0][3] == key, "before its time: the frame of now");
  CHECK(itemKeyAt(0, 3, 2000, key) && !strcmp(key, "00000000000000aa"), "from its time: the one drawn ahead");
  hiddenKeys.clear();
  for (const auto& k : keys[0]) hiddenKeys.push_back(keyValue(k.c_str()));
  clockNow = 1500;
  CHECK(skipHidden(0, 2, 1) == 2, "all hidden: it stays, and doesn't hang");

  // the Daily Review: through to its last screen, and asleep the day takes over
  reset();
  dash(0, 1), dash(1, 3, "previous", "review");
  plan({"e 1 00000000000000dd", "s 1", "w 1000 1", "c 1 1000 0", "w 2000 0", "w 3000 1"});
  CHECK(stepItem(1, 0, -1) == 0 && stepItem(1, 1, 1) == 2 && stepItem(1, 2, 1) == 3 && stepItem(1, 3, 1) == 3 &&
            stepItem(1, 3, -1) == 2, "no wrapping, and a last screen");
  st.chosenDash = 1, st.chosenItem = 2, st.chosenAt = 1100, st.pickItem[1] = 2, st.pickAt[1] = 1100;
  expect(1150, 1, 2, "in the middle of it: it stays");
  st.chosenItem = 3, st.pickItem[1] = 3;
  expect(1150, 0, 0, "finished: the next dashboard at once");
  CHECK(secondsToNextWake() == 870, "until its own turn");
  expect(3500, 0 + 1, 3, "finished and nothing else planned: it stays");

  // odd plans don't lead anywhere odd
  reset();
  dash(2, 2);
  plan({"w 1000 7", "c 99 1000 1", "v 2 1 1000 short", "nonsense", "", "w", "c 2 1000 9"});
  expect(1500, 2, 1, "a dashboard that isn't there: the first that is");
  dash(3, 0);
  dashes[3].present = false;
  plan({"w 1600 3"});
  expect(1700, 2, 1, "an empty one: the same");
  clockNow = 0;
  CHECK(secondsToNextWake() == DEFAULT_SLEEP_S, "no clock yet: half an hour");
  clockNow = 5000;
  st.nextSyncAt = 4000;
  const uint32_t s = secondsToNextWake();
  CHECK(s >= MIN_SLEEP_S && s <= MAX_SLEEP_S, "a sync time gone by");

  // the schedule for the menu
  reset();
  plan({"r 100 200 Tuesday 22 December|06:00-09:00|Morning|Weather, Daily Review\n"});
  CHECK(planR.size() == 1 && planR[0].span == "06:00-09:00" && planR[0].name == "Morning" &&
            planR[0].what == "Weather, Daily Review" && !planOld, "a part of the day");
  plan({"r 100 200 06%3A00-09%3A00%20Morning"});
  CHECK(planR.size() == 1 && planOld, "another version's format isn't shown");
  printf("plan checks passed: %d\n", passed);
}

static void replay(int argc, char** argv) {
  reset();
  FILE* f = fopen(argv[1], "r");
  char line[400];
  while (f && fgets(line, sizeof line, f)) {
    unsigned n, k, current;
    char a[20], b[20];
    if (sscanf(line, "i %u %u %16s", &n, &k, a) == 3) keys[n].push_back(a);
    else if (sscanf(line, "d %u %u %u %9s %9s", &n, &k, &current, a, b) == 5) {
      dashes[n].present = k > 0, dashes[n].count = k, dashes[n].current = current;
      strlcpy(dashes[n].left, a, 10), strlcpy(dashes[n].right, b, 10);
    } else if (sscanf(line, "sync=%u", &n) == 1) st.nextSyncAt = n;
    else if (line[1] == ' ') readPlanLine(line);
  }
  if (f) fclose(f);
  for (int i = 2; i < argc; i++) {
    uint8_t d;
    int16_t k;
    char key[17] = "";
    clockNow = strtoul(argv[i], nullptr, 10);
    planTarget(clockNow, d, k);
    st.dash = d, st.item = k;
    itemKeyAt(d, k, clockNow, key);
    printf("%u %d %d %s %u\n", (unsigned)clockNow, d, k, key, (unsigned)secondsToNextWake());
  }
}

int main(int argc, char** argv) {
  if (argc > 2) replay(argc, argv);
  else checks();
}
