#pragma once
// The little of Arduino that plan.h uses, for running it on a computer.
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>

using std::max;
using std::min;
template <class T, class L, class H>
T constrain(T v, L lo, H hi) { return v < (T)lo ? (T)lo : v > (T)hi ? (T)hi : v; }
inline uint32_t esp_random() { return 12345; }
inline size_t hostStrlcpy(char* d, const char* s, size_t n) {
  const size_t len = strlen(s);
  if (n) memcpy(d, s, min(len, n - 1)), d[min(len, n - 1)] = 0;
  return len;
}
#define strlcpy hostStrlcpy

class String : public std::string {
 public:
  using std::string::string;
  String() = default;
  String(const std::string& s) : std::string(s) {}
  String substring(size_t a, size_t b) const { return substr(a, b - a); }
};
