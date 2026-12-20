"""Persistent state (JSON on disk) and the shared HTTP client with caching."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any

import httpx

from .config import DATA_DIR

log = logging.getLogger("inkdash.store")


class State:
    """Small persistent key-value store, one JSON file per namespace.

    Widgets get `ctx.state(<namespace>)` -> dict-like with .save(). Used for
    things that must survive restarts: reading history, device telemetry,
    the Readwise highlight mirror.
    """

    def __init__(self, root: Path = DATA_DIR / "state"):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self._ns: dict[str, "Namespace"] = {}

    def __call__(self, ns: str) -> "Namespace":
        if ns not in self._ns:
            self._ns[ns] = Namespace(self.root / f"{ns}.json")
        return self._ns[ns]


class Namespace(dict):
    def __init__(self, path: Path):
        self.path = path
        try:
            super().__init__(json.loads(path.read_text()))
        except Exception:
            super().__init__()

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self, ensure_ascii=False, separators=(",", ":")))
        tmp.replace(self.path)


class Http:
    """Shared async HTTP client with a small TTL cache for GETs."""

    def __init__(self):
        self.client = httpx.AsyncClient(timeout=20, follow_redirects=True,
                                        headers={"User-Agent": "inkdash/1.0 (+e-paper dashboard)"})
        self._cache: OrderedDict[str, tuple[float, Any]] = OrderedDict()
        self._locks: dict[str, asyncio.Lock] = {}

    def _key(self, *parts) -> str:
        return hashlib.sha1(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()

    async def _cached(self, key: str, ttl: float, producer):
        hit = self._cache.get(key)
        if hit and hit[0] > time.time():
            return hit[1]
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            hit = self._cache.get(key)
            if hit and hit[0] > time.time():
                return hit[1]
            value = await producer()
            self._cache[key] = (time.time() + ttl, value)
            self._cache.move_to_end(key)
            while len(self._cache) > 300:
                self._cache.popitem(last=False)
            return value

    async def json(self, url: str, params: dict | None = None, headers: dict | None = None, ttl: float = 0,
                   method: str = "GET", body: Any = None) -> Any:
        async def go():
            r = await self.client.request(method, url, params=params, headers=headers, json=body)
            if r.status_code == 429:
                retry = r.headers.get("Retry-After", "60")
                raise RuntimeError(f"rate limited by {httpx.URL(url).host}, retry after {retry}s")
            r.raise_for_status()
            return r.json() if r.content else None

        if ttl <= 0:
            return await go()
        return await self._cached(self._key("json", method, url, params, headers, body), ttl, go)

    async def text(self, url: str, params=None, headers=None, method="GET", body=None) -> str:
        r = await self.client.request(method, url, params=params, headers=headers, json=body)
        r.raise_for_status()
        return r.text

    async def bytes(self, url: str, headers: dict | None = None, ttl: float = 86400) -> bytes:
        async def go():
            r = await self.client.get(url, headers=headers)
            r.raise_for_status()
            return r.content

        if ttl <= 0:  # big files stored elsewhere: don't push everything else out of the cache
            return await go()
        return await self._cached(self._key("bytes", url), ttl, go)

    async def close(self):
        await self.client.aclose()
