#!/bin/sh
# Installs extra packages your plugins need (/config/requirements.txt) into
# /config/pylib, once per change, so they survive container updates.
set -e
mkdir -p /config/pylib
if [ -f /config/requirements.txt ]; then
  sum=$(md5sum /config/requirements.txt | cut -d' ' -f1)
  if [ "$(cat /config/pylib/.installed 2>/dev/null)" != "$sum" ]; then
    echo "Installing plugin requirements..."
    pip install --no-cache-dir --upgrade --target /config/pylib -r /config/requirements.txt
    echo "$sum" > /config/pylib/.installed
  fi
fi

# Web UI + API on $PORT (for your reverse proxy); the X4-only API on $DEVICE_PORT (for the LAN).
CMD="python -m inkdash.serve"

# Unraid convention: run as PUID:PGID (99:100 = nobody:users) when given.
if [ -n "$PUID" ] && [ "$(id -u)" = "0" ]; then
  chown -R "$PUID:${PGID:-100}" /config
  exec setpriv --reuid="$PUID" --regid="${PGID:-100}" --clear-groups $CMD
fi
exec $CMD
