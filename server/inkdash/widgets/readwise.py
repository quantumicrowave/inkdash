"""Readwise (highlights) and Readwise Books (sessions, stats): highlights, the last reading session, the streak.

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

from ..plugins import Widget, clock, midnights, register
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


SOURCES = {"review": "Daily Review", "favorites": "Favourites", "all": "All highlights"}
CATEGORIES = {"books": "Books", "articles": "Articles", "tweets": "Tweets", "podcasts": "Podcasts",
              "supplementals": "Supplementals"}
SOURCE_LABELS = {"review": "Daily Review", "favorites": "Favourite", "all": ""}
MAX_POOL = 500
SEED = "inkdash"  # the rotation's order is a fixed shuffle: no runs of one book


def words(text: str) -> int:
    return len((text or "").split())


_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_URL = re.compile(r"(?:https?://|www\.)\S+")
_STRONG = re.compile(r"\*\*|__|`")
_EM = re.compile(r"(?<![\w*])\*(?=\S)(.+?)(?<=\S)\*(?![\w*])")
_HEAD = re.compile(r"(?m)^#{1,6} +")


def clean_text(text: str) -> str:
    """A highlight as it is read: images (Readwise keeps them as markdown) and bare links
    dropped, links reduced to their words, markdown emphasis and spare blank lines gone."""
    t = _IMAGE.sub(" ", text or "")
    t = _LINK.sub(r"\1", t)
    t = _URL.sub(" ", t)
    t = _EM.sub(r"\1", _STRONG.sub("", _HEAD.sub("", t)))
    t = re.sub(r"[ \t]+", " ", t)
    t = re.sub(r" *\n *", "\n", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def quality_issue(raw: str, text: str, min_words: int) -> str:
    """Why a highlight isn't worth a screen of its own ("" if it is): only an image or a
    link, hardly any words (numbers, symbols, a stray character or two), or too short."""
    if not text:
        return "only an image or a link"
    letters = sum(ch.isalpha() for ch in text)
    if letters < 0.6 * sum(not ch.isspace() for ch in text) or letters < 3:
        return "hardly any words"
    n = words(text)
    if min_words and n < min_words:
        return "mostly an image or a link" if len(text) < 0.5 * len(raw.strip()) else f"too short ({n} word{'s' if n != 1 else ''})"
    return ""


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def hidden(state) -> dict:
    """Highlights hidden from inkdash (on the X4 or in the web UI): id -> what it said."""
    return state("highlights").get("hidden") or {}


def hidden_version(state) -> str:
    return hashlib.sha1(",".join(sorted(hidden(state))).encode()).hexdigest()[:10]


def list_rules(ctx, opts: dict) -> dict:
    """What a Highlights widget plays: its highlight list's rules (`list:`), else its own
    options (source, categories, min_words, max_words, books, exclude_books, authors, tags)."""
    lid = opts.get("list")
    if lid:
        lists = ctx.cfg.highlight_lists or {}
        rules = lists.get(lid)
        if rules is None:  # deleted: play the first list there is
            if not lists:
                raise ValueError("make a highlight list on the Highlights tab")
            rules = next(iter(lists.values()))
        return dict(rules)
    return dict(opts)


def _lower(xs) -> set[str]:
    return {str(x).strip().lower() for x in xs or [] if str(x).strip()}


async def highlight_pool(ctx, opts: dict, include_hidden: bool = False,
                         include_left_out: bool = False) -> tuple[str, list[dict]]:
    """The highlights a Highlights dashboard goes through, in its order: (source, items).
    The Daily Review keeps Readwise's order and all of it; the others are a fixed shuffle
    of everything that passes the filters, so the rotation carries on through all of them.
    Their quality filter leaves out images, links, stray words and duplicates
    (`left_out` says why, with include_left_out)."""
    opts = list_rules(ctx, opts) if opts.get("source") != "review" else opts
    src = opts.get("source") or "favorites"
    cats = [c for c in opts.get("categories") or [] if c in CATEGORIES]
    max_w = int(opts.get("max_words") or 0)
    min_w = int(opts.get("min_words") or 0)
    hid = hidden(ctx.state)
    if src == "review":
        r = None
        try:
            r = await ctx.http.json(f"{API}/v2/review/", headers=_auth(ctx), ttl=3600)
        except Exception as e:
            if "404" not in str(e):
                raise
        items = [{"id": str(h.get("id") or ""), "text": h.get("text", ""), "note": h.get("note") or "",
                  "title": h.get("title"), "author": h.get("author"), "cover": h.get("image_url"),
                  "category": (h.get("source_type") or h.get("category") or "")}
                 for h in (r or {}).get("highlights", []) if not is_heading(h) and h.get("text")]
    else:
        st = await sync_mirror(ctx)
        items = [h for h in all_highlights(st) if h["text"]]
        if src == "favorites":
            items = [h for h in items if h["fav"]]
        items.sort(key=lambda h: h["id"])
        random.Random(SEED).shuffle(items)
    if src != "review":
        if cats:
            items = [h for h in items if h.get("category") in cats]
        books, skip, authors, tags = (_lower(opts.get(k)) for k in ("books", "exclude_books", "authors", "tags"))
        if books:
            items = [h for h in items if (h.get("title") or "").lower() in books]
        if skip:
            items = [h for h in items if (h.get("title") or "").lower() not in skip]
        if authors:
            items = [h for h in items if (h.get("author") or "").lower() in authors]
        if tags:
            items = [h for h in items if _lower(h.get("tags")) & tags]
    seen: set[str] = set()
    for h in items:
        raw, h["text"] = h["text"], clean_text(h["text"])
        h["left_out"] = ""
        if src == "review":
            continue
        h["left_out"] = quality_issue(raw, h["text"], min_w)
        key = _norm(h["text"])
        if not h["left_out"] and key in seen:
            h["left_out"] = "a duplicate"
        seen.add(key)
    if src == "review":
        items = [h for h in items if h["text"]]  # an image alone can't be shown
    if max_w:
        items = [h for h in items if words(h["text"]) <= max_w]
    if not include_left_out:
        items = [h for h in items if not h["left_out"]]
    for h in items:
        h["hidden"] = h.get("id") in hid
    if not include_hidden:
        items = [h for h in items if not h["hidden"]]
    return src, items if include_left_out else items[:MAX_POOL]


@register
class ReadwiseHighlight(Widget):
    name = "readwise_highlight"
    title = "Readwise Highlights"
    description = ("One highlight at a time from your Daily Review, your favourites or everything, optionally only "
                   "some kinds (books, articles…) and only those up to a length. The day timeline moves it on; "
                   "on the X4 one side button hides a highlight for good (the Daily Review: previous / next, and "
                   "past the last one the review is marked done in Readwise).")
    options = {
        "list": {"default": "", "help": "A highlight list from the Highlights tab (its rules replace the ones below)."},
        "source": {"default": "favorites", "help": "review | favorites | all"},
        "categories": {"default": [], "type": "list", "help": "Only these kinds: books, articles, tweets, podcasts, "
                                                              "supplementals (empty: all)."},
        "max_words": {"default": 0, "type": "int", "help": "Skip highlights longer than this many words (0: any)."},
        "min_words": {"default": 0, "type": "int",
                      "help": "Skip highlights shorter than this many words. Images, bare links, stray symbols "
                              "and duplicates are always left out (not for the Daily Review)."},
        "show_cover": {"default": True, "type": "bool"},
        "show_note": {"default": True, "type": "bool"},
        "show_source": {"default": True, "type": "bool", "help": "Small label saying where it came from."},
    }
    secrets = ["readwise_token"]
    ttl = 900

    def __init__(self, opts=None):
        super().__init__(opts)
        review = self.opts["source"] == "review"
        self.side = ("previous", "review") if review else ("hide", "next")
        self.side_help = "previous / next highlight; past the last one the review is done" if review \
            else "hide this highlight for good / next highlight"
        self.rotates = "daily" if review else "continuous"

    def cache_key(self, ctx):
        rules = (ctx.cfg.highlight_lists or {}).get(self.opts.get("list")) if self.opts.get("list") else None
        return json.dumps([ctx.page, ctx.now.date().isoformat() if self.opts["source"] == "review" else "",
                           hidden_version(ctx.state), rules], sort_keys=True)

    async def fetch(self, ctx):
        src, items = await highlight_pool(ctx, self.opts)
        if not items:
            return {"item": None, "source": src, "count": 0}
        n = len(items)
        sel = items[ctx.page % n]
        cover = await cover_bytes(ctx, sel.get("cover")) if self.opts["show_cover"] else None
        return {"item": {k: sel.get(k) for k in ("id", "text", "note", "title", "author")}, "cover": cover,
                "source": src, "count": n}

    def page_count(self, data):
        return data.get("count") or None

    def item_id(self, data):
        return str((data.get("item") or {}).get("id") or "")

    def draw(self, c, data, ctx):
        h = data.get("item")
        if not h:
            msg = {"favorites": "No favourite highlights match.", "review": "No Daily Review today."}
            c.error("Readwise", msg.get(data["source"], "No highlights match."))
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

    def draw_done(self, c, data, ctx):
        """After the last Daily Review highlight: a quiet, finished page."""
        n = int(data.get("count") or 0)
        cx, cy = c.w / 2, c.h / 2
        r = min(c.w, c.h) * 0.13
        c.draw.ellipse((cx - r, cy - r * 1.9 - r, cx + r, cy - r * 1.9 + r), outline=0, width=3)
        c.icon("check", (cx, cy - r * 1.9), size=r * 1.25, anchor="mm")
        c.text((cx, cy - r * 0.35), "Review complete", size=min(46, c.w * 0.075), family="serif", anchor="mm")
        line = f"{n} highlight{'s' if n != 1 else ''} · {ctx.now.strftime('%A %-d %B')}"
        c.text((cx, cy + r * 0.45), line, size=16, anchor="mm", fill=85 if c.gray4 else 0)
        c.hline(cy + r * 0.95, cx - 40, cx + 40)
        c.text((cx, cy + r * 1.45), "Marked as done in Readwise.", size=15, anchor="mm",
               fill=85 if c.gray4 else 0)


@register
class ReadingSession(Widget):
    name = "reading_session"
    side = ("previous", "next")
    side_help = "earlier / later reading sessions"
    title = "Last reading session"
    description = ("Your most recent Readwise Books session: the book, when and how long you read, how far you got, "
                   "words and words per minute (how far you got times the book's word count: the edition's in "
                   "Readwise Books, else the same book's in Readwise Reader, else its pages at 275 words each; "
                   "the Books API has no reading-speed figure), "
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

    def stamp(self, ctx):
        return ctx.now.date().isoformat()  # "today 14:58" becomes "yesterday" at midnight

    def changes(self, start, end):
        return midnights(start, end)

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
        total, origin = (await bookwise.word_counts(ctx, {int(sess["book_id"]): book})).get(int(sess["book_id"]), (0, ""))
        words = bookwise.session_words(sess, book, total)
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
            # no word count for this edition: estimated from its pages
            "approx": origin == "pages",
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
        when = _when(sess.get("started_at"), ctx.now, ctx.clock12)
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
        approx = "≈" if data.get("approx") else ""
        if data.get("words"):
            stats.append(f"{approx}{data['words']:,} words")
        if data.get("wpm"):
            stats.append(f"{approx}{data['wpm']} wpm")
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
            heading, recap, italic = "ABOUT THE BOOK", _sentences(b["summary"], 220), False
        if data.get("caption") and heading != "YOUR NOTE" and recap:
            recap = data["caption"] + "\n\n" + recap
        if not recap:
            return
        c.text((0, top), heading, size=12, weight="bold")
        # never smaller than 16 px: what doesn't fit is cut, not shrunk to an unreadable size
        c.text_box((0, top + 20, c.w, c.h - top - 20), recap, max_size=22, min_size=16, family="serif",
                   italic=italic, line_spacing=1.3)


def _sentences(text: str, limit: int) -> str:
    """The first sentences of a blurb, up to about `limit` characters (at least one sentence,
    cut at a word with … if that one is longer)."""
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    parts = re.split(r"(?<=[.!?…])\s+", text)
    out = ""
    for p in parts:
        if out and len(out) + 1 + len(p) > limit:
            break
        out = f"{out} {p}".strip()
    if len(out) > limit * 1.4:
        out = out[: int(limit * 1.4)].rsplit(" ", 1)[0].rstrip(",;:") + "…"
    return out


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


def _when(iso: str | None, now: datetime, twelve: bool = False) -> str:
    if not iso:
        return ""
    dt = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(now.tzinfo)
    days = (now.date() - dt.date()).days
    day = "today" if days <= 0 else "yesterday" if days == 1 else dt.strftime("%A") if days < 7 else dt.strftime("%-d %b")
    return f"{day} {clock(dt, twelve)}"


@register
class ReadingStreak(Widget):
    name = "reading_streak"
    title = "Reading streak"
    description = ("Calendar of the last few weeks of reading (any day with a session is shaded, darker for more), "
                   "your streak up to yesterday (today's reading can't break it yet) and this year's book goal. From the Readwise Books API: words per day are estimated from each session's start "
                   "and end position times the book's length; minutes and XP come straight from its stats. "
                   "The highlights metric counts Readwise highlights per day instead.")
    options = {
        "metric": {"default": "minutes", "help": "What shades a day: minutes | words | xp | sessions | highlights | auto"},
        "layout": {"default": "heatmap", "help": "heatmap (weeks across, like GitHub) | calendar (month grid with day numbers) | week (this week, large)"},
        "weeks": {"default": 18, "type": "int", "help": "Weeks shown (the heatmap shows fewer if they don't fit)."},
        "thresholds": {"default": None, "type": "list",
                       "help": "Four lower bounds for the shades, e.g. [1, 2000, 6000, 12000] words."},
        "show_goal": {"default": True, "type": "bool", "help": "Books finished this year vs. your goal."},
    }
    secrets = ["readwise_token"]
    ttl = 1800

    def stamp(self, ctx):
        return ctx.now.date().isoformat()  # the streak and "this week" move on at midnight

    def changes(self, start, end):
        return midnights(start, end)

    DEFAULT_THRESHOLDS = {"words": [1, 2000, 6000, 12000], "minutes": [1, 15, 35, 70],
                          "xp": [1, 4000, 12000, 25000], "sessions": [1, 2, 3, 5], "highlights": [1, 3, 8, 15]}

    async def fetch(self, ctx):
        series: dict[str, dict[str, int]] = {"words": {}, "minutes": {}, "xp": {}, "sessions": {}, "highlights": {}}
        goal = None
        if self.opts["metric"] != "highlights":
            series |= await bookwise.daily_series(ctx)
            if self.opts["show_goal"]:
                goal = await bookwise.year_summary(ctx)
        if self.opts["metric"] == "highlights":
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

        # up to yesterday: today's reading (usually before bed) can't break it yet
        streak, d = 0, today - timedelta(1)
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
        if self.opts["layout"] == "week":
            self._week(c, today, level, shades, streak, week_txt)
        elif self.opts["layout"] == "calendar":
            self._calendar(c, today, weeks, level, shades, streak, week_txt, goal_txt)
        else:
            self._heatmap(c, today, weeks, level, shades, streak, week_txt + " this week" + (" · " + goal_txt if goal_txt else ""))

    def _week(self, c, today, level, shades, streak, week_txt):
        """The streak, large, over this week's seven days (for small spaces)."""
        c.icon("fire" if streak else "fire-off", (0, 20), size=34, anchor="lm")
        c.text((42, 20), f"{streak}-day streak" if streak != 1 else "1-day streak", size=24, weight="bold", anchor="lm",
               max_width=c.w - 42)
        gap = 7
        cell = min((c.w - 6 * gap) / 7, c.h - 40 - 30 - 22)
        x0, y = (c.w - (7 * cell + 6 * gap)) / 2, 40 + (c.h - 40 - 22 - cell - 20) / 2 + 20
        monday = today - timedelta(days=today.weekday())
        for i, lab in enumerate("MTWTFSS"):
            day = monday + timedelta(days=i)
            x = x0 + i * (cell + gap)
            c.text((x + cell / 2, y - 5), lab, size=13, weight="bold" if day == today else "medium", anchor="md")
            if day > today:
                c.rect((x, y, cell, cell), radius=6, outline=170)
                continue
            lv = level(day.isoformat())
            if lv:
                c.gray((x, y, cell, cell), shades[lv], radius=6)
            else:
                c.rect((x, y, cell, cell), radius=6)
            if day == today:
                c.rect((x - 3, y - 3, cell + 6, cell + 6), width=2, radius=8)
        c.text((c.w / 2, y + cell + 12), week_txt + " this week", size=16, anchor="ma", max_width=c.w)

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
        head, months_h = 34, 16
        gh = c.h - head - 12 - months_h
        cell = max(5, min(gh / 8.2, 30))  # 7 cells + 6 gaps of 0.2 cell
        gap = max(2, round(cell * 0.2))
        weeks = min(weeks, int((c.w - 24 + gap) // (cell + gap)))
        # sit at the bottom: any spare height goes above, under whatever is on top
        grid_h = 7 * cell + 6 * gap
        y_head = c.h - months_h - grid_h - 12 - head
        c.icon("fire" if streak else "fire-off", (0, y_head + head / 2), size=30, anchor="lm")
        c.text((36, y_head + head / 2), f"{streak}-day streak", size=22, weight="bold", anchor="lm")
        c.text((c.w, y_head + head / 2), week_txt, size=14, anchor="rm", max_width=c.w - 230)
        top = y_head + head + 12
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
