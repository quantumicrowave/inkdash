#!/bin/sh
set -e

# Web UI + API on $PORT (for your reverse proxy); the X4-only API on $DEVICE_PORT (for the LAN).
CMD="python -m inkdash.serve"

# Unraid convention: run as PUID:PGID (99:100 = nobody:users) when given.
if [ -n "$PUID" ] && [ "$(id -u)" = "0" ]; then
  chown -R "$PUID:${PGID:-100}" /config
  exec setpriv --reuid="$PUID" --regid="${PGID:-100}" --clear-groups $CMD
fi
exec $CMD
