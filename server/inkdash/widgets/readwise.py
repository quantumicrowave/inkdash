"""Readwise and Readwise Reader: highlights, last book + recap, reading streak.

Highlights are mirrored locally (/config/data/state/readwise.json) through the
export API, incrementally, so a random or favourite highlight never needs a
live API call and the 20-requests-a-minute limits are never close.
"""
from __future__ import annotations

import asyncio
import json
import hashlib
import io
import random
import re
import time
from datetime import date, datetime, timedelta, timezone

from PIL import Image

from ..plugins import Widget, register
from . import bookwise

API = "https://readwise.io/api"
_sync_lock = asyncio.Lock()
MIRROR_MAX_AGE = 1800  # seconds between incremental exports


def _auth(ctx):
    (token,) = ctx.require("readwise_token")
    return {"Authorization": f"Token {token}"}


async def sync_mirror(ctx, budget: float = 12.0) -> dict:
    """Incremental Readwise export into ctx.state('readwise'). Resumable: a big
    first sync is spread over several calls of ~`budget` seconds each."""
    st = ctx.state("readwise")
    if st.get("synced_at", 0) > time.time() - MIRROR_MAX_AGE and not st.get("cursor"):
        return st
    async with _sync_lock:
        books = st.setdefault("books", {})
        if not st.get("cursor"):
            st["run_started"] = datetime.now(timezone.utc).isoformat()
            st["run_after"] = st.get("updated_after")
        deadline = time.time() + budget
        while True:
            params = {}
            if st.get("run_after"):
                params["updatedAfter"] = st["run_after"]
            if st.get("cursor"):
                params["pageCursor"] = st["cursor"]
            page = await ctx.http.json(f"{API}/v2/export/", params=params, headers=_auth(ctx))
            for b in page.get("results", []):
                bid = str(b["user_book_id"])
                book = books.setdefault(bid, {"h": {}})
                book.update({"title": b.get("readable_title") or b.get("title"), "author": b.get("author"),
                             "category": b.get("category"), "cover": b.get("cover_image_url"),
                             "source": b.get("source")})
                for h in b.get("highlights", []):
                    hid = str(h["id"])
                    if h.get("is_deleted") or h.get("is_discard"):
                        book["h"].pop(hid, None)
                        continue
                    book["h"][hid] = {"text": h.get("text", ""), "note": h.get("note") or "",
                                      "fav": bool(h.get("is_favorite")),
                                      "at": h.get("highlighted_at") or h.get("created_at"),
                                      "tags": [t.get("name") for t in h.get("tags") or []]}
            st["cursor"] = page.get("nextPageCursor")
            st.save()
            if not st["cursor"]:
                st["updated_after"] = st.pop("run_started")
                st.pop("run_after", None)
                st["synced_at"] = time.time()
                st.save()
                break
            if time.time() > deadline:
                break  # continue next call
        return st


_HEADING = re.compile(r"^\.?h[1-6]$", re.I)


def is_heading(h: dict) -> bool:
    """Readwise's .h1-.h6 action tags turn a "highlight" into a chapter or section
    heading (Readwise Books adds them for chapters); they aren't passages to show."""
    tags = [t if isinstance(t, str) else (t or {}).get("name", "") for t in h.get("tags") or []]
    note = (h.get("note") or "").strip()
    return any(_HEADING.match(str(t).strip()) for t in tags) or bool(re.match(r"^\.h[1-6]\b", note, re.I))


def all_highlights(st: dict) -> list[dict]:
    out = []
    for bid, b in st.get("books", {}).items():
        for hid, h in b.get("h", {}).items():
            if is_heading(h):
                continue
            out.append(h | {"id": hid, "book_id": bid, "title": b.get("title"), "author": b.get("author"),
                            "cover": b.get("cover"), "category": b.get("category")})
    return out


async def cover_bytes(ctx, url: str | None) -> bytes | None:
    if not url:
        return None
    try:
        return await ctx.http.bytes(url, ttl=7 * 86400)
    except Exception:
        return None


def open_image(data: bytes | None):
    if not data:
        return None
    try:
        return Image.open(io.BytesIO(data))
    except Exception:
        return None


DAY_KEYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def rule_matches(rule: dict, now: datetime) -> bool:
    days = rule.get("days") or list(DAY_KEYS)
    if DAY_KEYS[now.weekday()] not in days:
        return False
    if not rule.get("from") and not rule.get("to"):
        return True
    a = _hhmm(rule.get("from", "00:00"))
    b = _hhmm(rule.get("to", "24:00"))
    m = now.hour * 60 + now.minute
    return (a <= m < b) if a < b else (m >= a or m < b)


def _hhmm(s: str) -> int:
    h, m = str(s).split(":")
    return int(h) * 60 + int(m)


SOURCE_LABELS = {"review": "Daily review", "random": "From your library", "favorites": "Favourite",
                 "recent": "Recently highlighted", "book": "From this book", "tag": "Tagged"}


@register
class ReadwiseHighlight(Widget):
    name = "readwise_highlight"
    side_buttons = "previous / next highlight"
    title = "Readwise highlight"
    description = ("One highlight at a time. It changes by itself every `rotate_minutes`; `rules` choose what to "
                   "show when (e.g. the Daily Review in the morning, favourites at night, one book on weekends). "
                   "The side buttons only nudge it one step forward or back; that offset resets when the device's "
                   "button hold expires.")
    options = {
        "source": {"default": "random", "help": "When no rule matches: review | random | favorites | recent | book | tag"},
        "rules": {"default": [], "type": "list",
                  "help": "First match wins: {days: [mon..sun], from: '07:00', to: '11:00', source: review, "
                          "book: 'title part', tag: name}"},
        "rotate_minutes": {"default": 60, "type": "int", "help": "How often the highlight changes on its own."},
        "limit": {"default": 500, "type": "int", "help": "Most highlights to step through (and keep on the X4), up to 500."},
        "book": {"default": "", "help": "For source=book: part of the book title."},
        "tag": {"default": "", "help": "For source=tag: highlight tag name."},
        "categories": {"default": [], "type": "list", "help": "Only these: books, articles, tweets, podcasts…"},
        "max_chars": {"default": 700, "type": "int", "help": "Skip highlights longer than this."},
        "show_cover": {"default": True, "type": "bool"},
        "show_note": {"default": True, "type": "bool"},
        "show_source": {"default": True, "type": "bool", "help": "Small label saying where it came from."},
    }
    secrets = ["readwise_token"]
    ttl = 900

    def _rule(self, ctx) -> dict:
        for r in self.opts["rules"] or []:
            if isinstance(r, dict) and rule_matches(r, ctx.now):
                return {"source": r.get("source", self.opts["source"]), "book": r.get("book", self.opts["book"]),
                        "tag": r.get("tag", self.opts["tag"])}
        return {"source": self.opts["source"], "book": self.opts["book"], "tag": self.opts["tag"]}

    def _bucket(self, ctx) -> int:
        return int(ctx.now.timestamp() // (max(1, int(self.opts["rotate_minutes"])) * 60))

    def _limit(self) -> int:
        return max(1, min(500, int(self.opts["limit"] or 500)))

    def cache_key(self, ctx):
        if ctx.absolute:  # the item doesn't depend on the hour, only which one is current does
            return json.dumps([ctx.page, self._rule(ctx), ctx.now.date().isoformat(), self._bucket(ctx)])
        return json.dumps([ctx.page, self._bucket(ctx), self._rule(ctx), ctx.now.date().isoformat()])

    async def _pool(self, ctx, rule) -> tuple[str, list[dict]]:
        src = rule["source"]
        if src == "review":
            try:
                r = await ctx.http.json(f"{API}/v2/review/", headers=_auth(ctx), ttl=3600)
                items = [{"text": h.get("text", ""), "note": h.get("note") or "", "title": h.get("title"),
                          "author": h.get("author"), "cover": h.get("image_url")} for h in r.get("highlights", [])
                         if not is_heading(h)]
                if items:
                    return src, items
            except Exception as e:
                if "404" not in str(e):
                    raise
            src = "random"
        st = await sync_mirror(ctx)
        pool = [h for h in all_highlights(st) if h["text"] and len(h["text"]) <= int(self.opts["max_chars"])]
        if self.opts["categories"]:
            pool = [h for h in pool if h.get("category") in self.opts["categories"]]
        if src == "favorites":
            pool = [h for h in pool if h["fav"]]
        elif src == "book" and rule.get("book"):
            needle = rule["book"].lower()
            pool = [h for h in pool if needle in (h.get("title") or "").lower()]
        elif src == "tag" and rule.get("tag"):
            pool = [h for h in pool if rule["tag"] in h.get("tags", [])]
        if src == "recent":
            pool.sort(key=lambda h: h.get("at") or "", reverse=True)
            return src, pool[:self._limit()]
        pool.sort(key=lambda h: h["id"])
        random.Random(ctx.now.date().isoformat() + src).shuffle(pool)
        return src, pool[:self._limit()]

    async def fetch(self, ctx):
        rule = self._rule(ctx)
        src, items = await self._pool(ctx, rule)
        if not items:
            return {"item": None, "source": src}
        n = len(items)
        if ctx.absolute:
            # items in a stable order (so a saved frame stays valid); the rotation only
            # moves which one is current
            stable = sorted(range(n), key=lambda k: str(items[k].get("id") or items[k].get("text", "")))
            pos = {orig: k for k, orig in enumerate(stable)}
            current = 0 if src == "recent" else pos[self._bucket(ctx) % n]
            sel = items[stable[ctx.page % n]]
        else:
            # recent: newest first, stepping back with the buttons; others rotate on their own
            sel = items[(ctx.page if src == "recent" else self._bucket(ctx) + ctx.page) % n]
            current = 0
        cover = await cover_bytes(ctx, sel.get("cover")) if self.opts["show_cover"] else None
        return {"item": {k: sel.get(k) for k in ("text", "note", "title", "author")}, "cover": cover, "source": src,
                "count": n, "current": current}

    def page_count(self, data):
        return data.get("count")

    def current_item(self, data):
        return int(data.get("current") or 0)

    def draw(self, c, data, ctx):
        h = data.get("item")
        if not h:
            msg = {"favorites": "No favourite highlights yet.", "review": "No Daily Review today."}
            c.error("Readwise", msg.get(data["source"], "No highlights matched."))
            return
        img = open_image(data.get("cover"))
        big = c.h > 330 and img is not None
        foot = 96 if big else (44 if c.h > 160 else 30)
        c.icon("format-quote-open", (0, 0), size=30, anchor="la")
        text = h["text"].strip()
        note = (h.get("note") or "").strip() if self.opts["show_note"] else ""
        body_h = c.h - foot - 40
        note_h = min(body_h * 0.28, 70) if note else 0
        c.text_box((0, 36, c.w, body_h - note_h), text, max_size=min(56, c.h * 0.12) if big else 34, min_size=13,
                   family="serif", line_spacing=1.32)
        if note:
            c.hline(36 + body_h - note_h + 2, 0, 40)
            c.text_box((0, 36 + body_h - note_h + 8, c.w, note_h - 8), note, max_size=15, min_size=11,
                       italic=True, family="serif")
        c.hline(c.h - foot + 4, 0, c.w, dotted=True)
        label = SOURCE_LABELS.get(data["source"], "") if self.opts["show_source"] else ""
        label_w = 0
        if label:
            bb = c.text((c.w, c.h - 4), label.upper(), size=11, weight="medium", anchor="rd",
                        fill=85 if c.gray4 else 0)
            label_w = bb[2] - bb[0] + 16
        if big:
            th = foot - 16
            _, _, tw, _ = c.image(img, (0, c.h - th, th * 0.7, th), fit="contain", align="left")
            x = tw + 14
            c.text_box((x, c.h - th, c.w - x - label_w, th * 0.62), h.get("title") or "", max_size=18,
                       min_size=12, weight="bold", valign="bottom", line_spacing=1.15)
            c.text((x, c.h - th * 0.3), h.get("author") or "", size=14, anchor="lm", max_width=c.w - x - label_w)
        else:
            attrib = " · ".join(s for s in (h.get("title"), h.get("author")) if s)
            c.text((0, c.h - foot / 2 + 4), attrib, size=min(16, foot * 0.4), weight="medium", anchor="lm",
                   max_width=c.w - label_w - 8)


@register
class ReadwiseBook(Widget):
    name = "readwise_book"
    side_buttons = "previous / next book"
    title = "Last book + recap"
    description = ("The book you most recently read: cover, progress, last session and a recap. From the Readwise "
                   "Books API (your reading sessions; recap = the book's publisher summary, or your review), else "
                   "Readwise Reader, else Readwise highlights. Side buttons go back through recent books.")
    options = {
        "source": {"default": "auto", "help": "auto | books | reader | readwise (auto tries them in that order)"},
        "recap": {"default": "summary", "help": "Readwise Books: summary (publisher description) | review (yours, "
                                                "falls back to summary)"},
        "categories": {"default": ["epub", "pdf"], "type": "list", "help": "Reader categories counted as books."},
        "recap_highlights": {"default": 3, "type": "int", "help": "Highlights used as the recap for Readwise books."},
        "books": {"default": 5, "type": "int", "help": "How many recent books the side buttons step through."},
    }
    secrets = ["readwise_token"]
    ttl = 1800

    def cache_key(self, ctx):
        return str(ctx.page)

    async def _reader_books(self, ctx):
        after = (datetime.now(timezone.utc) - timedelta(days=365)).isoformat()
        docs, cursor = [], None
        for cat in self.opts["categories"]:
            cursor = None
            for _ in range(5):
                params = {"category": cat, "updatedAfter": after}
                if cursor:
                    params["pageCursor"] = cursor
                r = await ctx.http.json(f"{API}/v3/list/", params=params, headers=_auth(ctx), ttl=1800)
                docs += [d for d in r.get("results", []) if d.get("last_opened_at") and not d.get("parent_id")]
                cursor = r.get("nextPageCursor")
                if not cursor:
                    break
        docs.sort(key=lambda d: d["last_opened_at"], reverse=True)
        return [{"title": d.get("title"), "author": d.get("author"), "recap": d.get("summary") or "",
                 "progress": d.get("reading_progress"), "cover": d.get("image_url"),
                 "when": d.get("last_opened_at"), "words": d.get("word_count"), "kind": "reader"} for d in docs[:30]]

    async def _readwise_books(self, ctx):
        st = await sync_mirror(ctx)
        books = []
        for bid, b in st.get("books", {}).items():
            if b.get("category") != "books" or not b.get("h"):
                continue
            hs = sorted(b["h"].values(), key=lambda h: h.get("at") or "", reverse=True)
            books.append({"title": b.get("title"), "author": b.get("author"), "cover": b.get("cover"),
                          "when": hs[0].get("at"), "kind": "readwise", "count": len(hs),
                          "recap_items": [h["text"] for h in hs[: int(self.opts["recap_highlights"])]]})
        books.sort(key=lambda b: b["when"] or "", reverse=True)
        return books[:30]

    async def _bookwise_books(self, ctx):
        st = await bookwise.sync_sessions(ctx)
        sessions = sorted(st.get("sessions", {}).values(), key=lambda s: s.get("started_at") or "", reverse=True)
        last: dict[int, dict] = {}
        for sess in sessions:
            if sess.get("book_id") is not None:
                last.setdefault(int(sess["book_id"]), sess)
        order = list(last)[:30]
        current = await bookwise.books_on_shelf(ctx, "currently_reading")
        for b in current:  # on the shelf but no session yet
            if int(b["id"]) not in last:
                order.append(int(b["id"]))
        books = await bookwise.books_by_ids(ctx, order)
        out = []
        for bid in order:
            b = books.get(bid)
            if not b or b.get("status") == "deleted":
                continue
            p = b.get("product") or {}
            sess = last.get(bid) or {}
            recap = p.get("summary") or ""
            if self.opts["recap"] == "review" and b.get("review"):
                recap = b["review"]
            out.append({
                "title": b.get("title") or p.get("title"), "author": b.get("author") or p.get("author"),
                "recap": recap, "progress": b.get("progress"), "words": p.get("word_count"),
                "cover": p.get("cover_thumbnail_url") or p.get("cover_url"), "kind": "books",
                "when": sess.get("ended_at") or sess.get("started_at") or b.get("status_changed_at"),
                "session_min": round((sess.get("total_time_seconds") or 0) / 60) or None,
                "status": b.get("status"), "rating": b.get("rating"),
            })
        return out

    async def fetch(self, ctx):
        src = self.opts["source"]
        books = []
        if src in ("auto", "books"):
            try:
                books = await self._bookwise_books(ctx)
            except Exception:
                if src == "books":
                    raise
        if not books and src in ("auto", "reader"):
            books = await self._reader_books(ctx)
        if not books and src in ("auto", "readwise"):
            books = await self._readwise_books(ctx)
        books = books[:max(1, int(self.opts["books"] or 5))]
        if not books:
            return {"books": []}
        i = ctx.page_index(len(books))
        cover = await cover_bytes(ctx, books[i].get("cover"))
        return {"books": books, "index": i, "cover": cover}

    def page_count(self, data):
        return len(data["books"]) or None

    def draw(self, c, data, ctx):
        if not data["books"]:
            c.error("No books", "Nothing opened in Reader or highlighted in Readwise yet.")
            return
        b = data["books"][data["index"]]
        img = open_image(data.get("cover"))
        if c.w > c.h * 1.25:
            self._wide(c, b, img, data["index"], ctx)
            return
        cover_w = min(c.w * 0.34, c.h * 0.42) if img else 0
        cover_h = cover_w * 1.5
        if img:
            c.image(img, (0, 0, cover_w, cover_h), fit="contain", align="left")
        x = cover_w + 16 if img else 0
        tw = c.w - x
        c.text((x, 0), _label(b, data["index"]).upper(), size=12, weight="bold")
        c.text_box((x, 20, tw, cover_h * 0.45 if img else 70), b.get("title") or "Untitled", max_size=30,
                          min_size=16, family="serif", weight="bold", line_spacing=1.15)
        y = 20 + (cover_h * 0.45 if img else 70) + 4
        if b.get("author"):
            c.text((x, y), b["author"], size=16, max_width=tw)
            y += 26
        if b["kind"] in ("reader", "books") and b.get("progress") is not None:
            pct = b["progress"]
            c.rect((x, y + 4, tw, 12), radius=6)
            c.gray((x + 2, y + 6, max(2, (tw - 4) * pct), 8), 1.0, radius=4)
            words = f" · {b['words']:,} words" if b.get("words") else ""
            c.text((x, y + 24), f"{round(pct * 100)}% read{words}", size=13)
            y += 44
        elif b["kind"] == "readwise":
            c.text((x, y), f"{b['count']} highlights", size=13)
            y += 24
        if b.get("when"):
            c.text((x, y), "Last read " + _ago(b["when"], ctx.now), size=13)
        top = max(cover_h, y + 20) + 14
        if top >= c.h - 40:
            return
        c.hline(top - 7, 0, c.w, dotted=True)
        c.text((0, top), "RECAP", size=12, weight="bold")
        recap = b.get("recap") or "\n".join(f"“{t.strip()}”" for t in b.get("recap_items", []))
        if not recap:
            recap = "No summary available for this book."
        c.text_box((0, top + 20, c.w, c.h - top - 20), recap, max_size=22, min_size=12, family="serif",
                   line_spacing=1.3)


    def _wide(self, c, b, img, index, ctx):
        """Landscape: cover down the left, details and recap to its right."""
        x = 0
        if img:
            cw = min(c.h / 1.5, c.w * 0.32)
            _, _, w, _ = c.image(img, (0, 0, cw, c.h), fit="contain", align="left", valign="top")
            x = w + 22
        tw = c.w - x
        c.text((x, 0), _label(b, index).upper(), size=12, weight="bold")
        title_h = min(84, c.h * 0.24)
        c.text_box((x, 18, tw, title_h), b.get("title") or "Untitled", max_size=32, min_size=16, family="serif",
                   weight="bold", line_spacing=1.12)
        y = 18 + title_h + 4
        meta = []
        if b.get("author"):
            c.text((x, y), b["author"], size=17, max_width=tw)
            y += 28
        if b["kind"] in ("reader", "books") and b.get("progress") is not None:
            pct = b["progress"]
            bar_w = tw * 0.55
            c.rect((x, y + 3, bar_w, 12), radius=6)
            c.gray((x + 2, y + 5, max(2, (bar_w - 4) * pct), 8), 1.0, radius=4)
            c.text((x + bar_w + 10, y + 9), f"{round(pct * 100)}%", size=14, weight="bold", anchor="lm")
            y += 24
            if b.get("words"):
                meta.append(f"{b['words']:,} words")
        elif b["kind"] == "readwise":
            meta.append(f"{b['count']} highlights")
        if b.get("when"):
            meta.append("last read " + _ago(b["when"], ctx.now)
                        + (f" for {b['session_min']} min" if b.get("session_min") else ""))
        if meta:
            c.text((x, y), " · ".join(meta), size=13, max_width=tw)
            y += 22
        y += 10
        c.hline(y, x, c.w, dotted=True)
        y += 10
        c.text((x, y), "RECAP", size=12, weight="bold")
        recap = b.get("recap") or "\n".join(f"“{t.strip()}”" for t in b.get("recap_items", [])) \
            or "No summary available for this book."
        c.text_box((x, y + 20, tw, c.h - y - 20), recap, max_size=21, min_size=12, family="serif",
                   line_spacing=1.3)


@register
class ReadingSession(Widget):
    name = "reading_session"
    side_buttons = "earlier / later reading sessions"
    title = "Last reading session"
    description = ("Your most recent Readwise Books session: the book, when and how long you read, how far you got, "
                   "and a recap made of the passages you highlighted during that session. (The Books API doesn't "
                   "expose the in-app AI recap, so your highlights stand in for it; with none, the book's own "
                   "summary is shown.) Side buttons step back through earlier sessions.")
    options = {
        "recap_fallback": {"default": "latest", "help": "With no highlights in the session: latest (newest highlight "
                                                      "from the book) | summary | caption | none"},
        "max_highlights": {"default": 4, "type": "int"},
        "sessions": {"default": 3, "type": "int", "help": "How many recent sessions the side buttons step through."},
    }
    secrets = ["readwise_token"]
    ttl = 900

    def cache_key(self, ctx):
        return str(ctx.page)

    def page_count(self, data):
        return data.get("count") or None

    async def fetch(self, ctx):
        data = await self._fetch(ctx)
        data["count"] = getattr(self, "_count", None)
        return data

    async def _fetch(self, ctx):
        st = await bookwise.sync_sessions(ctx)
        sessions = sorted((s for s in st.get("sessions", {}).values() if s.get("book_id") is not None),
                          key=lambda s: s.get("started_at") or "", reverse=True)
        sessions = sessions[:max(1, int(self.opts["sessions"] or 3))]
        self._count = len(sessions) or None
        if not sessions:
            return {"session": None}
        i = ctx.page % len(sessions)
        sess = sessions[i]
        books = await bookwise.books_by_ids(ctx, [sess["book_id"]])
        book = books.get(int(sess["book_id"])) or {}
        product = book.get("product") or {}
        title = book.get("title") or product.get("title") or ""
        # highlights made while this session was running (Readwise syncs Books highlights),
        # else the latest highlight from the same book
        hl: list[str] = []
        latest = None
        try:
            mirror = await sync_mirror(ctx)
            everything = all_highlights(mirror)
            t0 = _ts(sess.get("started_at")) - 120
            t1 = _ts(sess.get("ended_at") or sess.get("started_at")) + 900
            cands = [h for h in everything if h.get("at") and t0 <= _ts(h["at"]) <= t1]
            same = [h for h in cands if title and _same_book(title, h.get("title") or "")]
            hl = [h["text"] for h in sorted(same if title else cands, key=lambda h: h["at"])]
            if not hl and title:
                book_hl = [h for h in everything if _same_book(title, h.get("title") or "") and h.get("text")]
                if book_hl:
                    latest = max(book_hl, key=lambda h: h.get("at") or "")["text"]
        except Exception:
            pass
        words = bookwise.session_words(sess, book)
        minutes = (sess.get("total_time_seconds") or 0) / 60
        cover = await cover_bytes(ctx, product.get("cover_thumbnail_url") or product.get("cover_url"))
        return {
            "session": {k: sess.get(k) for k in ("started_at", "ended_at", "total_time_seconds", "format",
                                                 "percent_at_start", "percent_at_end", "page_at_start",
                                                 "page_at_end", "total_highlights", "total_xp")},
            "caption": sess.get("caption"),
            "book": {"title": title, "author": book.get("author") or product.get("author"),
                     "progress": book.get("progress"), "summary": product.get("summary") or "",
                     "status": book.get("status")},
            "highlights": hl, "latest_highlight": latest, "cover": cover, "index": i,
            "words": words, "wpm": round(words / minutes) if words and minutes >= 1 else None,
        }

    def draw(self, c, data, ctx):
        sess = data.get("session")
        if not sess:
            c.error("No sessions yet", "Read something in Readwise Books and it will show up here.")
            return
        b = data["book"]
        img = open_image(data.get("cover"))
        head_h = min(c.h * 0.42, 140)
        x = 0
        if img:
            cw = min(head_h / 1.5, c.w * 0.18)
            _, _, w, _ = c.image(img, (0, 0, cw, head_h), fit="contain", align="left", valign="top")
            x = w + 18
        tw = c.w - x
        when = _when(sess.get("started_at"), ctx.now)
        label = ("Last session" if data["index"] == 0 else "Earlier session") + (f" · {when}" if when else "")
        c.text((x, 0), label.upper(), size=12, weight="bold")
        th = min(40, head_h * 0.3)
        c.text_box((x, 18, tw, th), b["title"] or "Untitled", max_size=28, min_size=15, family="serif",
                   weight="bold", line_spacing=1.1)
        y = 18 + th + 2
        if b.get("author"):
            c.text((x, y), b["author"], size=15, max_width=tw)
            y += 24
        stats = []
        mins = round((sess.get("total_time_seconds") or 0) / 60)
        if mins:
            stats.append(f"{mins} min")
        if sess.get("percent_at_start") is not None and sess.get("percent_at_end") is not None:
            p0, p1 = sess["percent_at_start"] * 100, sess["percent_at_end"] * 100
            nd = 0 if round(p0) != round(p1) else 1
            stats.append(f"{p0:.{nd}f}% → {p1:.{nd}f}%")
        elif sess.get("page_at_start") is not None and sess.get("page_at_end") is not None:
            stats.append(f"p. {sess['page_at_start']} → {sess['page_at_end']}")
        if data.get("words"):
            stats.append(f"{data['words']:,} words")
        if data.get("wpm"):
            stats.append(f"{data['wpm']} wpm")
        n_hl = len(data["highlights"]) or (sess.get("total_highlights") or 0)
        if n_hl:
            stats.append(f"{n_hl} highlight{'s' if n_hl != 1 else ''}")
        if stats:
            c.text((x, y), " · ".join(stats), size=15, weight="medium", max_width=tw)
            y += 24
        if b.get("progress") is not None and y + 14 < head_h:
            bar = tw * 0.6
            c.rect((x, y + 2, bar, 10), radius=5)
            c.gray((x + 2, y + 4, max(2, (bar - 4) * b["progress"]), 6), 1.0, radius=3)
            c.text((x + bar + 8, y + 7), f"{round(b['progress'] * 100)}% of the book", size=12, anchor="lm")
        top = head_h + 12
        if top > c.h - 50:
            return
        c.hline(top - 6, 0, c.w, dotted=True)
        recap, heading, italic = "", "", False
        fb = self.opts["recap_fallback"]
        if data["highlights"]:
            heading = "WHAT YOU HIGHLIGHTED"
            recap = "\n".join(f"“{t.strip()}”" for t in data["highlights"][: int(self.opts["max_highlights"])])
        elif fb == "latest" and data.get("latest_highlight"):
            heading, recap = "LATEST HIGHLIGHT FROM THIS BOOK", f"“{data['latest_highlight'].strip()}”"
        elif fb == "caption" and data.get("caption"):
            heading, recap = "YOUR NOTE", data["caption"]
        elif fb != "none" and b.get("summary"):
            heading, recap, italic = "ABOUT THE BOOK", b["summary"], False
        if data.get("caption") and heading != "YOUR NOTE" and recap:
            recap = data["caption"] + "\n\n" + recap
        if not recap:
            return
        c.text((0, top), heading, size=12, weight="bold")
        c.text_box((0, top + 20, c.w, c.h - top - 20), recap, max_size=22, min_size=12, family="serif",
                   italic=italic, line_spacing=1.3)


def _ts(iso: str | None) -> float:
    if not iso:
        return 0.0
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _same_book(a: str, b: str) -> bool:
    a, b = a.lower().split(":")[0].strip(), b.lower().split(":")[0].strip()
    return bool(a and b) and (a in b or b in a)


def _when(iso: str | None, now: datetime) -> str:
    if not iso:
        return ""
    dt = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(now.tzinfo)
    days = (now.date() - dt.date()).days
    day = "today" if days <= 0 else "yesterday" if days == 1 else dt.strftime("%A") if days < 7 else dt.strftime("%-d %b")
    return f"{day} {dt.strftime('%H:%M')}"


def _label(b: dict, index: int) -> str:
    status = b.get("status")
    if status == "finished":
        return "Finished"
    if status == "paused":
        return "Paused"
    if status == "currently_reading" or (index == 0 and status is None):
        return "Reading now"
    return "Recently read"


def _ago(iso: str, now: datetime) -> str:
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return ""
    days = (now.date() - dt.astimezone(now.tzinfo).date()).days
    return "today" if days <= 0 else "yesterday" if days == 1 else f"{days} days ago"


# ---------------------------------------------------------------- reading streak

async def snapshot_reader_progress(ctx) -> None:
    """Credits words read by diffing Reader's reading_progress between polls."""
    st = ctx.state("reading")
    snaps = st.setdefault("reader_snapshots", {})
    first_run = not st.get("reader_polled_at")
    after = st.get("reader_polled_at") or (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    started = datetime.now(timezone.utc).isoformat()
    cursor, docs = None, []
    for _ in range(5):
        params = {"updatedAfter": after}
        if cursor:
            params["pageCursor"] = cursor
        r = await ctx.http.json(f"{API}/v3/list/", params=params, headers=_auth(ctx))
        docs += r.get("results", [])
        cursor = r.get("nextPageCursor")
        if not cursor:
            break
    days = st.setdefault("days", {})
    for d in docs:
        if d.get("parent_id") or not d.get("word_count") or d.get("reading_progress") is None:
            continue
        prev = snaps.get(d["id"])
        p = float(d["reading_progress"])
        snaps[d["id"]] = p
        if first_run or prev is None or p <= prev:
            continue
        when = d.get("last_opened_at") or d.get("updated_at")
        day = datetime.fromisoformat(when.replace("Z", "+00:00")).astimezone(ctx.tz).date().isoformat()
        days[day] = days.get(day, 0) + int((p - prev) * d["word_count"])
    st["reader_polled_at"] = started
    st.save()


@register
class ReadingStreak(Widget):
    name = "reading_streak"
    title = "Reading streak"
    description = ("Calendar of the last few weeks of reading (any day with a session is shaded, darker for more), "
                   "your current streak and this year's book goal. From the Readwise Books API: words per day are estimated from each session's start "
                   "and end position times the book's word count; minutes and XP come straight from its stats. "
                   "Without Readwise Books it falls back to "
                   "Reader progress, then to highlights per day.")
    options = {
        "metric": {"default": "minutes", "help": "What shades a day: minutes | words | xp | sessions | highlights | auto"},
        "layout": {"default": "heatmap", "help": "heatmap (weeks across, like GitHub) | calendar (month grid with day numbers)"},
        "weeks": {"default": 18, "type": "int", "help": "Weeks shown (the heatmap shows fewer if they don't fit)."},
        "thresholds": {"default": None, "type": "list",
                       "help": "Four lower bounds for the shades, e.g. [1, 2000, 6000, 12000] words."},
        "show_goal": {"default": True, "type": "bool", "help": "Books finished this year vs. your goal."},
        "reader": {"default": False, "type": "bool",
                   "help": "Also count words from Readwise Reader progress (if you read in Reader)."},
    }
    secrets = ["readwise_token"]
    ttl = 1800

    DEFAULT_THRESHOLDS = {"words": [1, 2000, 6000, 12000], "minutes": [1, 15, 35, 70],
                          "xp": [1, 4000, 12000, 25000], "sessions": [1, 2, 3, 5], "highlights": [1, 3, 8, 15]}

    async def fetch(self, ctx):
        series: dict[str, dict[str, int]] = {"words": {}, "minutes": {}, "xp": {}, "sessions": {}, "highlights": {}}
        goal = None
        books_ok = False
        try:
            series |= await bookwise.daily_series(ctx)
            books_ok = True
            if self.opts["show_goal"]:
                goal = await bookwise.year_summary(ctx)
        except Exception:
            pass
        if self.opts["reader"]:
            try:
                await snapshot_reader_progress(ctx)
            except Exception:
                pass
        for day, n in ctx.state("reading").get("days", {}).items():  # Reader progress
            series["words"][day] = series["words"].get(day, 0) + n
        if self.opts["metric"] == "highlights" or (not books_ok and not series["words"]):
            st = await sync_mirror(ctx)
            for h in all_highlights(st):
                if h.get("at"):
                    day = datetime.fromisoformat(h["at"].replace("Z", "+00:00")).astimezone(ctx.tz).date()
                    series["highlights"][day.isoformat()] = series["highlights"].get(day.isoformat(), 0) + 1
        return {"series": series, "goal": goal}

    def draw(self, c, data, ctx):
        metric = self.opts["metric"]
        today = ctx.now.date()
        series_all = data["series"]
        if metric == "auto":
            recent = (today - timedelta(60)).isoformat()
            metric = next((m for m in ("minutes", "words", "highlights")
                           if any(k >= recent for k in series_all.get(m, {}))), "minutes")
        series = series_all.get(metric, {})
        active = series_all.get("sessions") or series_all.get("minutes") or series
        th = self.opts["thresholds"] or self.DEFAULT_THRESHOLDS[metric]

        def level(day: str) -> int:
            """0 = no reading at all; any day with a session is at least the lightest shade."""
            v = series.get(day, 0)
            lv = sum(1 for t in th if v >= t)
            return max(lv, 1) if active.get(day, 0) > 0 or v > 0 else 0

        streak, d = 0, today
        if not active.get(d.isoformat()):
            d -= timedelta(1)
        while active.get(d.isoformat(), 0) > 0:
            streak += 1
            d -= timedelta(1)
        week_start = today - timedelta(days=today.weekday())
        this_week = sum(series.get((week_start + timedelta(i)).isoformat(), 0) for i in range(7))
        if metric == "minutes":
            week_txt = f"{this_week // 60} h {this_week % 60:02d} min" if this_week >= 60 else f"{this_week} min"
        else:
            week_txt = f"{this_week:,} {dict(words='words', xp='XP', sessions='sessions').get(metric, metric)}"
        goal = data.get("goal") or {}
        goal_txt = ""
        if goal.get("books_finished") is not None:
            target = goal.get("target_books_read")
            goal_txt = f"{goal['books_finished']}{' of ' + str(target) if target else ''} books in {ctx.now.year}"

        weeks = int(self.opts["weeks"] or 18)
        shades = [0, 0.33, 0.67, 0.85, 1.0]
        if self.opts["layout"] == "calendar":
            self._calendar(c, today, weeks, level, shades, streak, week_txt, goal_txt)
        else:
            self._heatmap(c, today, weeks, level, shades, streak, week_txt + " this week" + (" · " + goal_txt if goal_txt else ""))

    def _calendar(self, c, today, weeks, level, shades, streak, week_txt, goal_txt):
        """Month-style grid: weekdays across, weeks down, day numbers in the cells."""
        head = 40
        c.icon("fire" if streak else "fire-off", (0, head / 2), size=34, anchor="lm")
        c.text((40, head / 2), f"{streak}-day streak", size=24, weight="bold", anchor="lm", max_width=c.w - 40)
        foot = 44 if goal_txt else 24
        top = head + 26
        gh, gw = c.h - top - foot - 6, c.w
        gap = 5
        cell = min((gw - 6 * gap) / 7, (gh - (weeks - 1) * gap) / weeks)
        x0 = (c.w - (7 * cell + 6 * gap)) / 2
        for i, lab in enumerate("MTWTFSS"):
            c.text((x0 + i * (cell + gap) + cell / 2, top - 6), lab, size=12, weight="medium", anchor="md")
        start = today - timedelta(days=today.weekday()) - timedelta(weeks=weeks - 1)
        for wk in range(weeks):
            for wd in range(7):
                day = start + timedelta(weeks=wk, days=wd)
                x, y = x0 + wd * (cell + gap), top + wk * (cell + gap)
                if day > today:
                    continue
                lv = level(day.isoformat())
                if lv == 0:
                    c.rect((x, y, cell, cell), radius=4)
                else:
                    c.gray((x, y, cell, cell), shades[lv], radius=4)
                if day == today:
                    c.rect((x - 3, y - 3, cell + 6, cell + 6), width=2, radius=6)
                if cell >= 18:
                    fill = 255 if lv >= 2 else 0
                    c.text((x + cell / 2, y + cell / 2), str(day.day), size=min(15, cell * 0.42),
                           weight="medium", anchor="mm", fill=fill)
        y = c.h - foot + 8
        c.text((0, y), "This week " + week_txt, size=15, weight="medium", max_width=c.w)
        if goal_txt:
            c.text((0, y + 21), goal_txt, size=14, max_width=c.w)

    def _heatmap(self, c, today, weeks, level, shades, streak, week_txt):
        head = 34
        c.icon("fire" if streak else "fire-off", (0, head / 2), size=30, anchor="lm")
        c.text((36, head / 2), f"{streak}-day streak", size=22, weight="bold", anchor="lm")
        c.text((c.w, head / 2), week_txt, size=14, anchor="rm", max_width=c.w - 230)
        top, months_h = head + 12, 18
        gh = c.h - top - months_h
        cell = max(5, min(gh / 8.2, 30))  # 7 cells + 6 gaps of 0.2 cell
        gap = max(2, round(cell * 0.2))
        weeks = min(weeks, int((c.w - 24 + gap) // (cell + gap)))
        x0 = 24 + (c.w - 24 - (weeks * (cell + gap) - gap)) / 2  # centred, room for M/W/F
        week_start = today - timedelta(days=today.weekday())
        start = week_start - timedelta(weeks=weeks - 1)
        for wi in range(weeks):
            for di in range(7):
                day = start + timedelta(weeks=wi, days=di)
                if day > today:
                    continue
                x, y = x0 + wi * (cell + gap), top + di * (cell + gap)
                lv = level(day.isoformat())
                if lv == 0:
                    c.rect((x, y, cell, cell), radius=2)
                else:
                    c.gray((x, y, cell, cell), shades[lv], radius=2)
                if day == today:
                    c.rect((x - 2, y - 2, cell + 4, cell + 4), width=1, radius=3)
            first = start + timedelta(weeks=wi)
            if first.day <= 7 and x0 + wi * (cell + gap) + 24 < c.w - 20:
                c.text((x0 + wi * (cell + gap), top + 7 * (cell + gap) + 1), first.strftime("%b"), size=11)
        for di, lab in ((0, "M"), (2, "W"), (4, "F")):
            c.text((x0 - 6, top + di * (cell + gap) + cell / 2), lab, size=11, anchor="rm")
