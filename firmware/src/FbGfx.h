#pragma once
// Adafruit_GFX drawing straight into the e-paper framebuffer (1 = white, MSB =
// leftmost pixel, 100 bytes per 800-px row). Used only for the device's own
// screens (setup, menu, errors); dashboards arrive fully rendered.
#include <Adafruit_GFX.h>
#include <EInkDisplay.h>

class FbGfx : public Adafruit_GFX {
 public:
  explicit FbGfx(EInkDisplay& d) : Adafruit_GFX(800, 480), disp(d) {}

  // Rotation 1 matches the server's "portrait" (buttons at the bottom), and the
  // CrossPoint Portrait mapping: logical (x, y) -> panel (y, 479 - x).
  void drawPixel(int16_t x, int16_t y, uint16_t color) override {
    if (x < 0 || y < 0 || x >= width() || y >= height()) return;
    int16_t px, py;
    switch (getRotation()) {
      case 1: px = y; py = 479 - x; break;
      case 2: px = 799 - x; py = 479 - y; break;
      case 3: px = 799 - y; py = x; break;
      default: px = x; py = y; break;
    }
    uint8_t* fb = disp.getFrameBuffer();
    if (!fb) return;
    const uint32_t idx = static_cast<uint32_t>(py) * 100 + (px >> 3);
    const uint8_t bit = 0x80 >> (px & 7);
    if (color) fb[idx] &= ~bit;  // color 1 = ink (black)
    else fb[idx] |= bit;
  }

  void clear() { disp.clearScreen(0xFF); }

  // Centered single line of text at baseline y.
  void centered(const char* s, int16_t y) {
    int16_t bx, by;
    uint16_t bw, bh;
    getTextBounds(s, 0, y, &bx, &by, &bw, &bh);
    setCursor((width() - bw) / 2 - bx, y);
    print(s);
  }

 private:
  EInkDisplay& disp;
};
