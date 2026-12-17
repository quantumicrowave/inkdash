#!/usr/bin/env sh
# Fetches the FreeInk SDK (display drivers, buttons, battery, power) at the
# commit this firmware was built and tested against.
set -e
cd "$(dirname "$0")/.."
SDK_COMMIT=883d3347a43782254ff028dc3dd1c0d32ba4ea22
if [ -L freeink-sdk ]; then rm freeink-sdk; fi
if [ ! -d freeink-sdk/.git ]; then
  git clone https://github.com/Free-Ink/freeink-sdk.git freeink-sdk
fi
git -C freeink-sdk fetch --depth 1 origin "$SDK_COMMIT" 2>/dev/null || git -C freeink-sdk fetch origin
git -C freeink-sdk checkout -q "$SDK_COMMIT"
echo "FreeInk SDK at $SDK_COMMIT"
