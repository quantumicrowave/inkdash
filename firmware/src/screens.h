#pragma once
// The X4's own screens: sync and update progress, and the schedule. Drawing only (no
// display, card or network calls), so they can be compiled and looked at on a
// computer. Text is always measured: it is cut or wrapped to its room, never run over it.
#include <Adafruit_GFX.h>
#include <Fonts/FreeSans9pt7b.h>
#include <Fonts/FreeSansBold12pt7b.h>
#include <Fonts/FreeSansBold18pt7b.h>
#include <Fonts/FreeSansBold9pt7b.h>

#include <vector>

namespace screens {

struct Rect {
  int16_t left, top, right, bottom;
};

inline int16_t textWidth(Adafruit_GFX& g, const String& s) {
  int16_t bx, by;
  uint16_t bw, bh;
  g.getTextBounds(s.c_str(), 0, 0, &bx, &by, &bw, &bh);
  return bx + bw;
}

// `s`, cut with ".." when it is wider than `room` pixels in the current font.
inline String fit(Adafruit_GFX& g, const String& s, int16_t room) {
  if (textWidth(g, s) <= room) return s;
  unsigned n = s.length();
  while (n > 1 && textWidth(g, s.substring(0, n) + "..") > room) n--;
  return s.substring(0, n) + "..";
}

inline void put(Adafruit_GFX& g, const String& s, int16_t x, int16_t y) {
  g.setCursor(x, y);
  g.print(s.c_str());
}

// Wraps `s` at spaces into at most `maxLines` lines; the last one is cut if there is more.
// Returns the number of lines (draw = false only counts).
inline int wrap(Adafruit_GFX& g, const String& s, int16_t x, int16_t y, int16_t room, int16_t lineH, int maxLines,
                bool draw = true) {
  int lines = 0;
  unsigned from = 0;
  while (from < s.length() && lines < maxLines) {
    unsigned end = from, next = s.length();
    while (end < s.length()) {
      const int sp = s.indexOf(' ', end + 1);
      const unsigned stop = sp < 0 ? s.length() : (unsigned)sp;
      if (stop != from && textWidth(g, s.substring(from, stop)) > room && end > from) break;
      end = stop;
      if (textWidth(g, s.substring(from, stop)) > room) break;  // one word wider than the line
    }
    next = end + 1;
    const bool last = lines == maxLines - 1;
    if (draw) put(g, fit(g, last ? s.substring(from) : s.substring(from, end), room), x, y + lines * lineH);
    lines++;
    from = next;
  }
  return lines;
}

inline void battery(Adafruit_GFX& g, int16_t x, int16_t y, uint8_t pct, uint16_t color) {
  g.drawRect(x, y, 26, 13, color);
  g.fillRect(x + 26, y + 4, 3, 5, color);
  g.fillRect(x + 2, y + 2, 22 * pct / 100 < 1 ? 1 : 22 * pct / 100, 9, color);
}

// Title on the left, battery on the right, a rule under them.
inline void header(Adafruit_GFX& g, const Rect& r, const char* title, uint8_t pct, const String& note = String()) {
  g.setTextWrap(false);
  g.setTextColor(1);
  g.setFont(&FreeSansBold12pt7b);
  put(g, title, r.left + 20, r.top + 32);
  g.setFont(&FreeSans9pt7b);
  const String p = String((int)pct) + "%";
  battery(g, r.right - 48, r.top + 18, pct, 1);
  int16_t x = r.right - 56 - textWidth(g, p);
  put(g, p, x, r.top + 30);
  if (note.length()) put(g, note, x - 24 - textWidth(g, note), r.top + 30);
  g.drawFastHLine(r.left + 16, r.top + 46, r.right - r.left - 32, 1);
}

// ---- progress ---------------------------------------------------------------------
struct Progress {
  const char* title = "";
  const char* steps[3] = {"", "", ""};
  uint8_t step = 0;        // the one going on; the ones before it are ticked
  String head, detail;     // what is happening, in big and in small
  uint32_t done = 0, total = 0;  // total 0: no bar
  String left, right;      // under the bar
  String foot;             // what POWER does
};

inline void centeredIn(Adafruit_GFX& g, const String& s, int16_t cx, int16_t y, int16_t room) {
  const String t = fit(g, s, room);
  put(g, t, cx - textWidth(g, t) / 2, y);
}

inline void progress(Adafruit_GFX& g, const Progress& p, uint8_t pct) {
  const int16_t W = g.width(), H = g.height();
  header(g, {0, 0, W, H}, p.title, pct);
  const int16_t mid = W / 2;

  // the steps: ticked, going on (filled ring), still to come (thin ring)
  const int16_t gap = W >= 600 ? 200 : 150, sy = H * 27 / 100, R = 15;
  for (int i = 0; i < 3; i++) {
    const int16_t x = mid + (i - 1) * gap;
    if (i < 2) {
      const int16_t a = x + R + 8, n = gap - 2 * R - 16;
      if (i < p.step) g.fillRect(a, sy - 1, n, 3, 1);
      else for (int16_t k = 0; k < n; k += 8) g.drawFastHLine(a + k, sy, 3, 1);
    }
    if (i < p.step) {
      g.fillCircle(x, sy, R, 1);
      for (int o = 0; o < 3; o++) {
        g.drawLine(x - 7, sy - 1 + o, x - 2, sy + 4 + o, 0);
        g.drawLine(x - 2, sy + 4 + o, x + 7, sy - 6 + o, 0);
      }
    } else {
      g.drawCircle(x, sy, R, 1);
      if (i == p.step) {
        for (int k = 1; k < 4; k++) g.drawCircle(x, sy, R - k, 1);
        g.fillCircle(x, sy, 5, 1);
      }
    }
    g.setFont(i == p.step ? &FreeSansBold9pt7b : &FreeSans9pt7b);
    centeredIn(g, p.steps[i], x, sy + R + 26, gap - 10);
  }

  g.setFont(&FreeSansBold18pt7b);
  centeredIn(g, p.head, mid, H * 54 / 100, W - 40);
  g.setFont(&FreeSans9pt7b);
  if (p.detail.length()) centeredIn(g, p.detail, mid, H * 54 / 100 + 32, W - 40);

  if (p.total) {
    const int16_t x = W >= 600 ? 100 : 36, w = W - 2 * x, y = H * 70 / 100, h = 20;
    const uint32_t d = p.done > p.total ? p.total : p.done;
    g.drawRoundRect(x, y, w, h, 10, 1);
    g.drawRoundRect(x + 1, y + 1, w - 2, h - 2, 9, 1);
    const int16_t full = w - 8, fill = (uint64_t)full * d / p.total;
    if (fill > 0) g.fillRoundRect(x + 4, y + 4, fill < 12 ? 12 : fill, h - 8, 6, 1);
    put(g, p.left, x + 4, y + h + 24);
    put(g, p.right, x + w - 4 - textWidth(g, p.right), y + h + 24);
  }
  if (p.foot.length()) centeredIn(g, p.foot, mid, H - 22, W - 40);
}

// ---- the schedule -------------------------------------------------------------------
struct Part {
  uint32_t a, z;                 // epoch seconds
  String day, span, name, what;  // "Tuesday 22 December", "06:00-09:00", rotation, its dashboards
};

static constexpr int16_t TIME_W = 150;

// Draws the parts from `first` on, as many as fit; returns the index of the first one that
// didn't. The part on now is a black row; a heading comes before each day.
inline size_t schedulePage(Adafruit_GFX& g, const Rect& r, const std::vector<Part>& parts, size_t first, uint32_t now,
                           bool draw) {
  g.setTextWrap(false);
  const bool narrow = r.right - r.left < 600;
  const int16_t x = r.left + 20, tx = narrow ? x + 12 : x + 12 + TIME_W, room = r.right - 32 - tx;
  int16_t y = r.top + 56;
  String day;
  size_t i = first;
  for (; i < parts.size(); i++) {
    const Part& p = parts[i];
    const bool cur = now && p.a <= now && now < p.z;
    const bool heading = !cur && p.day != day;
    g.setFont(&FreeSans9pt7b);
    const int lines = p.what.length() ? wrap(g, p.what, 0, 0, room, 21, 2, false) : 0;
    const int16_t h = 32 + lines * 21 + (narrow ? 22 : 0);
    if (i > first && y + h + (heading ? 30 : 0) > r.bottom - 8) break;
    if (heading) {
      if (draw) {
        g.setTextColor(1);
        g.setFont(&FreeSansBold9pt7b);
        put(g, p.day, x, y + 20);
      }
      y += 30;
      day = p.day;
    }
    if (draw) {
      if (cur) g.fillRoundRect(x, y, r.right - 16 - x, h, 8, 1);
      else if (!heading && i > first) g.drawFastHLine(x + 12, y - 2, r.right - 28 - x - 12, 1);
      g.setTextColor(cur ? 0 : 1);
      g.setFont(&FreeSans9pt7b);
      int16_t ty = y + 22;
      put(g, cur && narrow ? p.span + "  now" : p.span, x + 12, ty);
      if (narrow) ty += 22;
      else if (cur) put(g, "now", x + 12, ty + 21);
      g.setFont(&FreeSansBold9pt7b);
      put(g, fit(g, p.name, room), tx, ty);
      g.setFont(&FreeSans9pt7b);
      if (lines) wrap(g, p.what, tx, ty + 21, room, 21, 2);
      g.setTextColor(1);
    }
    y += h + 6;
  }
  return i;
}

}  // namespace screens
