"""Firmware offered to the X4 over WiFi, and fetching new builds from GitHub releases."""
from __future__ import annotations

import logging
import re
from datetime import datetime

from fastapi import HTTPException

from . import VERSION
from .config import FIRMWARE_DIR

log = logging.getLogger("inkdash.firmware")
MARKER = re.compile(rb"INKDASH_FW_VERSION=([^;\x00]{1,31});")


def local_info() -> dict | None:
    bin_ = FIRMWARE_DIR / "firmware.bin"
    ver = FIRMWARE_DIR / "version.txt"
    if bin_.exists() and ver.exists():
        return {"version": ver.read_text().strip(), "size": bin_.stat().st_size,
                "uploaded": datetime.fromtimestamp(bin_.stat().st_mtime).isoformat(timespec="seconds")}
    return None


def store(data: bytes) -> str:
    if len(data) < 100_000 or data[0] != 0xE9:
        raise HTTPException(400, "that is not an ESP32 application image (firmware.bin)")
    m = MARKER.search(data)
    if not m:
        raise HTTPException(400, "no inkdash version marker found; build it from the inkdash firmware folder")
    version = m.group(1).decode()
    FIRMWARE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = FIRMWARE_DIR / "firmware.bin.tmp"
    tmp.write_bytes(data)
    tmp.replace(FIRMWARE_DIR / "firmware.bin")
    (FIRMWARE_DIR / "version.txt").write_text(version)
    return version


def remove() -> None:
    for f in ("firmware.bin", "version.txt"):
        (FIRMWARE_DIR / f).unlink(missing_ok=True)


def _vtuple(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3]) or (0,)


async def latest_release(cfg, http) -> dict:
    """Newest `firmware-v*` release of the configured repo (published by its GitHub Action), up
    to the server's own version: a newer firmware may expect what this server doesn't send.
    `held` is the newest one when it has to wait for the server."""
    repo = cfg.device.get("firmware_repo") or "quantumicrowave/inkdash"
    try:
        rels = await http.json(f"https://api.github.com/repos/{repo}/releases", params={"per_page": 20},
                               headers={"Accept": "application/vnd.github+json"}, ttl=600)
    except Exception as e:
        return {"error": f"GitHub: {e}", "repo": repo}
    best, held = None, ""
    for r in rels or []:
        tag = r.get("tag_name", "")
        if not tag.startswith("firmware-v") or r.get("draft"):
            continue
        asset = next((a for a in r.get("assets", []) if a.get("name", "").endswith(".bin")), None)
        if not asset:
            continue
        v = tag.removeprefix("firmware-v")
        if _vtuple(v) > _vtuple(VERSION):
            held = v if not held or _vtuple(v) > _vtuple(held) else held
            continue
        if best is None or _vtuple(v) > _vtuple(best["version"]):
            best = {"version": v, "url": asset["browser_download_url"], "published": r.get("published_at"),
                    "notes": (r.get("body") or "")[:2000], "repo": repo}
    if not best:
        return {"error": f"firmware {held} needs the server updated first" if held else
                f"no firmware-v* release with a .bin in {repo}", "repo": repo, "held": held}
    best["held"] = held
    cur = local_info()
    best["offered"] = cur["version"] if cur else None
    best["newer"] = cur is None or _vtuple(best["version"]) > _vtuple(cur["version"])
    return best


async def auto_update(cfg, http) -> None:
    rel = await latest_release(cfg, http)
    if rel.get("url") and rel.get("newer"):
        version = store(await http.bytes(rel["url"], ttl=60))
        log.info("downloaded firmware %s from %s; the X4 installs it on its next wake", version, rel["repo"])
