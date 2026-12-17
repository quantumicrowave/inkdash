"""Readwise Books API (https://readwise.io/books_api): books, reading sessions, stats.

Sessions are mirrored into /config/data/state/books.json (incrementally, via
`updated_after`), so a year of history costs one request per refresh, and words
read per day can be estimated from each session's start/end position times the
book's word count.
"""
from __future__ import annotations

import asyncio
import time
from datetime import date, datetime, timedelta, timezone

API = "https://readwise.io/books/api/v1"
_lock = asyncio.Lock()
SESSION_SYNC_EVERY = 900  # seconds
HISTORY_DAYS = 400


def _auth(ctx) -> dict:
    (token,) = ctx.require("readwise_token")  # the Books API takes the same Readwise token
    return {"Authorization": f"Token {token}"}


async def _paged(ctx, path: str, params: dict, max_pages: int = 10) -> list[dict]:
    out, cursor = [], None
    for _ in range(max_pages):
        p = dict(params)
        if cursor:
            p["cursor"] = cursor
        r = await ctx.http.json(f"{API}{path}", params=p, headers=_auth(ctx))
        out += r.get("results", [])
        cursor = r.get("next")
        if not cursor:
            break
        # `next` may be a full URL or a bare cursor
        if isinstance(cursor, str) and "cursor=" in cursor:
            cursor = cursor.split("cursor=", 1)[1].split("&", 1)[0]
    return out


async def sync_sessions(ctx) -> dict:
    """Mirror of reading sessions: {"sessions": {id: session}, "synced_at": ts, "updated_after": iso}."""
    st = ctx.state("books")
    if st.get("synced_at", 0) > time.time() - SESSION_SYNC_EVERY:
        return st
    async with _lock:
        sessions = st.setdefault("sessions", {})
        started = datetime.now(timezone.utc).isoformat()
        if not st.get("updated_after"):
            since = (datetime.now(timezone.utc) - timedelta(days=HISTORY_DAYS)).isoformat()
            rows = await _paged(ctx, "/sessions", {"started_after": since, "order": "started_at", "limit": 1000})
        else:
            rows = await _paged(ctx, "/sessions", {"updated_after": st["updated_after"], "order": "updated",
                                                   "include_deleted": "true", "limit": 1000})
        for s in rows:
            sid = str(s["id"])
            if s.get("is_deleted"):
                sessions.pop(sid, None)
                continue
            sessions[sid] = {k: s.get(k) for k in (
                "book_id", "started_at", "ended_at", "local_date", "format", "total_time_seconds", "total_xp",
                "percent_at_start", "percent_at_end", "page_at_start", "page_at_end",
                "seconds_at_start", "seconds_at_end", "total_highlights")}
        cutoff = (date.today() - timedelta(days=HISTORY_DAYS)).isoformat()
        for sid in [k for k, v in sessions.items() if (v.get("local_date") or "9") < cutoff]:
            sessions.pop(sid)
        st["updated_after"] = started
        st["synced_at"] = time.time()
        st.save()
        return st


async def books_by_ids(ctx, ids, ttl: int = 900) -> dict[int, dict]:
    """Books with their embedded catalog product. Not mirrored: progress edits
    don't bump `updated`, so these are fetched fresh (cached `ttl` seconds)."""
    ids = sorted({int(i) for i in ids if i is not None})
    out: dict[int, dict] = {}
    for i in range(0, len(ids), 100):
        chunk = ids[i:i + 100]
        r = await ctx.http.json(f"{API}/books", params={"ids": ",".join(map(str, chunk)), "limit": 100},
                                headers=_auth(ctx), ttl=ttl)
        for b in r.get("results", []):
            out[int(b["id"])] = b
    return out


async def books_on_shelf(ctx, status: str, limit: int = 20, ttl: int = 900) -> list[dict]:
    r = await ctx.http.json(f"{API}/books", params={"status": status, "limit": limit}, headers=_auth(ctx), ttl=ttl)
    return r.get("results", [])


async def sessions_by_day(ctx, days: int = 366) -> dict[str, dict]:
    to = ctx.now.date()
    frm = to - timedelta(days=min(days, 366) - 1)
    r = await ctx.http.json(f"{API}/stats/sessions-by-day", params={"from": frm.isoformat(), "to": to.isoformat()},
                            headers=_auth(ctx), ttl=600)
    return {d["date"]: d for d in r.get("results", [])}


async def year_summary(ctx) -> dict:
    return await ctx.http.json(f"{API}/stats/summary", params={"period": "year", "year": ctx.now.year},
                               headers=_auth(ctx), ttl=1800)


WORDS_PER_PAGE = 275  # a typical printed page, for editions without a word count


def book_words(book: dict | None) -> tuple[int, bool]:
    """(words in the edition, whether that is estimated from its page count)."""
    product = (book or {}).get("product") or {}
    if product.get("word_count"):
        return int(product["word_count"]), False
    pages = product.get("page_count") or (book or {}).get("manual_total_pages")
    return (int(pages) * WORDS_PER_PAGE, True) if pages else (0, False)


def session_words(s: dict, book: dict | None) -> int:
    """Words read in one session: how far the position moved times the edition's length.
    The Books API has no words-read figure of its own."""
    words, _ = book_words(book)
    product = (book or {}).get("product") or {}
    fmt = s.get("format")
    if s.get("percent_at_end") is not None and s.get("percent_at_start") is not None:
        frac = s["percent_at_end"] - s["percent_at_start"]
    elif s.get("page_at_end") is not None and s.get("page_at_start") is not None:
        pages = product.get("page_count") or (book or {}).get("manual_total_pages")
        if not words and not pages:
            return max(0, int((s["page_at_end"] - s["page_at_start"]) * WORDS_PER_PAGE))
        frac = (s["page_at_end"] - s["page_at_start"]) / pages if pages else 0
    elif fmt == "audiobook" and s.get("seconds_at_end") is not None and s.get("seconds_at_start") is not None:
        total = (book or {}).get("manual_total_seconds")
        frac = (s["seconds_at_end"] - s["seconds_at_start"]) / total if total else 0
    else:
        frac = 0
    return max(0, int(min(frac, 1.0) * words))


async def daily_series(ctx) -> dict[str, dict[str, int]]:
    """{"words": {day: n}, "minutes": {...}, "xp": {...}, "sessions": {...}} from Readwise Books."""
    days = await sessions_by_day(ctx)
    minutes = {d: round(v["total_time_seconds"] / 60) for d, v in days.items() if v["total_time_seconds"]}
    xp = {d: v["total_xp"] for d, v in days.items() if v["total_xp"]}
    count = {d: v["session_count"] for d, v in days.items() if v["session_count"]}
    words: dict[str, int] = {}
    try:
        st = await sync_sessions(ctx)
        sessions = list(st.get("sessions", {}).values())
        books = await books_by_ids(ctx, {s["book_id"] for s in sessions}, ttl=6 * 3600)
        for s in sessions:
            w = session_words(s, books.get(int(s["book_id"])) if s.get("book_id") is not None else None)
            if w and s.get("local_date"):
                words[s["local_date"]] = words.get(s["local_date"], 0) + w
    except Exception:
        pass  # minutes/xp still work
    return {"words": words, "minutes": minutes, "xp": xp, "sessions": count}
