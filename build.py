#!/usr/bin/env python3
"""Build The Vigil, a one-page headline sheet.

    python3 build.py           fetch every feed in feeds.toml, write site/index.html
    python3 build.py --check   fetch every feed and report how each one did; write nothing

Only Python's standard library is used (3.11 or newer, for tomllib), so nothing
needs installing, here or on the GitHub machine that rebuilds the page.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import email.utils
import html
import json
import os
import re
import socket
import sys
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG = HERE / "feeds.toml"
TEMPLATE = HERE / "page.html"
OUT = HERE / "site" / "index.html"

# Sites see this name when the builder asks for their feed. It says plainly
# what is asking instead of pretending to be a web browser.
USER_AGENT = "Mozilla/5.0 (compatible; TheVigil/1.0; personal feed reader)"
TIMEOUT_S = 20
MAX_BYTES = 20_000_000  # anything bigger is not a feed (S2's podcast feed, every episode since 2019, is 8.5 MB)
UTC = dt.timezone.utc


# ---------------------------------------------------------------- reading feeds

def fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, "
                  "text/xml;q=0.9, */*;q=0.5",
    })
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
        data = resp.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("response too large to be a feed")
    return data


def _local(tag) -> str:
    """'{http://www.w3.org/2005/Atom}entry' -> 'entry'.

    Feeds mix several XML vocabularies (RSS, Atom, Media RSS, Dublin Core), so
    matching on the bare element name lets one reader handle all of them."""
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


_TAG_RE = re.compile(r"<[^>]+>")
_SPACE_RE = re.compile(r"\s+")


def clean_text(s: str) -> str:
    """Flatten a feed title to plain text.

    Some feeds put HTML tags or doubly escaped entities (&amp;amp;) in titles."""
    s = html.unescape(html.unescape(s or ""))
    s = _TAG_RE.sub("", s)
    return _SPACE_RE.sub(" ", s).strip()


def parse_date(text: str | None) -> dt.datetime | None:
    """RSS dates look like 'Fri, 27 Nov 2026 14:03:00 GMT'; Atom dates like
    '2026-11-27T14:03:00Z'. Returns a UTC time, or None if neither fits."""
    if not text or not text.strip():
        return None
    text = text.strip()
    try:
        when = email.utils.parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        try:
            when = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return when.astimezone(UTC)


def _item_link(el) -> str | None:
    guid = None
    for child in el:
        name = _local(child.tag)
        if name == "link":
            href = child.get("href")
            if href:  # Atom: <link rel="alternate" href="..."/>; no rel means alternate
                if child.get("rel", "alternate") == "alternate":
                    return href.strip()
            elif child.text and child.text.strip():  # RSS: <link>...</link>
                return child.text.strip()
        elif name == "guid" and child.text and child.get("isPermaLink", "true") != "false":
            guid = child.text.strip()  # RSS items may carry their address only here
    return guid


def _item_image(el) -> str | None:
    # Media RSS thumbnails (YouTube, many news sites), or an image enclosure.
    for node in el.iter():
        url = node.get("url")
        if not url or not url.startswith("https://"):
            continue
        name = _local(node.tag)
        if name == "thumbnail":
            return url
        if name in ("content", "enclosure") and (
                node.get("medium") == "image" or (node.get("type") or "").startswith("image/")):
            return url
    return None


def _item_audio(el) -> str | None:
    # A podcast episode's sound file: <enclosure url="https://...mp3" type="audio/mpeg"/>.
    for child in el:
        url = child.get("url") or ""
        if _local(child.tag) == "enclosure" and (child.get("type") or "").startswith("audio/") \
                and url.startswith("https://"):
            return url
    return None


_DATE_FIELDS = ("published", "pubDate", "date", "issued", "updated")  # most to least preferred

# How sites label their ads, shopping deals and paid posts. These were read off
# the real feeds: NY Post files deals under nypost.com/shopping/..., Fox tags
# them fox-news/deals or fox-news/commerce, The Drive tags them "Deals",
# Breaking Defense "Sponsored Content". Only whole tags and whole parts of the
# address count, so news ABOUT shopping (NYT's "Shopping and Retail" or
# "E-Commerce" tags) and words like "deal" in a headline are not caught.
AD_CATEGORIES = {
    "deals", "shopping", "commerce", "coupons", "affiliate", "advertorial", "promoted",
    "sponsored", "sponsored content", "sponsored post", "sponsor content",
    "partner content", "paid content", "paid post", "gift-guide", "holiday-gift-guide",
}
AD_PATH_PARTS = {
    "shopping", "deals", "commerce", "coupons", "affiliate", "advertorial", "brandvoice",
    "sponsored", "sponsored-content", "partner-content", "paid-content", "paid-post",
    "gift-guide", "gift-guides", "essentials", "underscored",  # CBS Essentials, CNN Underscored
}


def is_ad(it: dict, skip_words=()) -> bool:
    for tag in it.get("categories", ()):
        tag = tag.strip().lower()
        # Fox's tags are paths ("fox-news/deals/gift"), so check each part too.
        if tag in AD_CATEGORIES or AD_CATEGORIES.intersection(tag.split("/")):
            return True
    path = urllib.parse.urlsplit(it["link"]).path.lower()
    if AD_PATH_PARTS.intersection(path.split("/")):
        return True
    title = it["title"].lower()
    return any(word.lower() in title for word in skip_words)


def parse_feed(data: bytes) -> list[dict]:
    """Return the items of an RSS 1.0/2.0 or Atom feed, in the feed's own order."""
    root = ET.fromstring(data)
    items = []
    for el in root.iter():
        if _local(el.tag) not in ("item", "entry"):
            continue
        fields: dict[str, str] = {}
        categories = []
        for child in el:
            name = _local(child.tag)
            if name in ("title", "description", "summary", "encoded", *_DATE_FIELDS) and name not in fields:
                fields[name] = "".join(child.itertext())
            elif name == "category":  # RSS: <category>Deals</category>; Atom: <category term="Deals"/>
                value = (child.get("term") or child.text or "").strip()
                if value:
                    categories.append(value)
        title = clean_text(fields.get("title", ""))
        # A podcast episode may have no web page, only its sound file.
        link = _item_link(el) or _item_audio(el)
        if not title or not link or not link.startswith(("https://", "http://")):
            continue
        when = None
        for key in _DATE_FIELDS:
            when = parse_date(fields.get(key))
            if when:
                break
        items.append({"title": title, "link": link, "when": when, "image": _item_image(el),
                      "audio": _item_audio(el), "categories": categories,
                      "summary": _short(fields.get("description") or fields.get("summary")),
                      "body": fields.get("encoded") or fields.get("description") or ""})
    return items


def plain_text(markup: str, limit: int = 6000) -> str:
    """HTML to plain text that keeps its line breaks (S2's Wire is laid out by line)."""
    text = re.sub(r"<br\s*/?>|</p>|</li>|</h\d>", "\n", markup or "", flags=re.IGNORECASE)
    text = html.unescape(_TAG_RE.sub("", text)).replace("\xa0", " ")
    lines = [_SPACE_RE.sub(" ", line).strip() for line in text.splitlines()]
    text = "\n".join(line for line in lines if line)
    return text if len(text) <= limit else text[:limit].rsplit("\n", 1)[0] + "\n…"


def _short(text: str | None, limit: int = 300) -> str:
    """A feed's own one-paragraph summary of an item, as plain text, cut at a word.
    It goes to Claude with the headline; the page itself never shows it."""
    # A space where each tag was, so "<li>CBS News</li><li>U.S. strikes" doesn't run together.
    text = clean_text(_TAG_RE.sub(" ", html.unescape(html.unescape(text or ""))))
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0] + "…"


def describe(exc: Exception) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        return f"HTTP {exc.code}"
    if isinstance(exc, urllib.error.URLError):
        return f"could not connect ({exc.reason})"
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return "timed out"
    if type(exc).__name__ == "MissingFredKey":
        return "needs the FRED_API_KEY secret on GitHub"
    if isinstance(exc, ET.ParseError):
        return "not a readable feed"
    return f"{type(exc).__name__}: {exc}"


_YOUTUBE_ID = re.compile(r"(?:youtube\.com/watch\?(?:[^#]*&)?v=|youtu\.be/)([A-Za-z0-9_-]{11})")


def youtube_id(link: str) -> str | None:
    """'https://www.youtube.com/watch?v=abc123DEF45' -> 'abc123DEF45', so the page
    can play the video in its own player instead of sending you to YouTube."""
    m = _YOUTUBE_ID.search(link)
    return m.group(1) if m else None


def _mentions(title: str, words) -> bool:
    title = title.lower()
    return any(w.lower() in title for w in words)


def load_feed(feed: dict, skip_words=(), data=None) -> dict:
    """Parse one feed, leaving out its ads. `data` is the feed's downloaded bytes
    (or the error from downloading it); if not given, the feed is fetched here.

    Never raises: one broken feed must not stop the page."""
    try:
        if isinstance(data, Exception):
            raise data
        items = parse_feed(data if data is not None else fetch(feed["url"]))
    except Exception as exc:  # network trouble, bad XML, odd servers: skip it this time
        return {"feed": feed, "items": [], "error": describe(exc), "ads": 0}
    kept = [it for it in items if not is_ad(it, skip_words)]
    ads = len(items) - len(kept)
    items = kept
    for it in items:
        it["source"] = feed["name"]
        it["video_id"] = youtube_id(it["link"])
        it["video"] = (feed.get("video", False) or it["video_id"] is not None
                       or "youtube.com/watch" in it["link"])
        it["feature"] = feed.get("feature", False)
        # A podcast feed only lends its episodes' sound files to lines with the
        # same title (S2's Wire); it never adds lines of its own.
        it["podcast"] = feed.get("podcast", False)
        if it["podcast"]:
            # S2's episode notes are the whole written brief; Claude's summary reads them.
            it["notes"] = plain_text(it["body"])
        del it["body"]
        if feed.get("source_from_title"):
            # Google News titles end with the outlet: "Headline - Outlet Name"
            head, sep, tail = it["title"].rpartition(" - ")
            if sep and head and tail:
                it["title"], it["source"] = head, tail
    if feed.get("skip_shorts"):
        items = [it for it in items if "/shorts/" not in it["link"]]
    if feed.get("only_titles"):
        items = [it for it in items if _mentions(it["title"], feed["only_titles"])]
    if feed.get("skip_titles"):
        items = [it for it in items if not _mentions(it["title"], feed["skip_titles"])]
    return {"feed": feed, "items": items, "error": None, "ads": ads}


# ---------------------------------------------------------------- sorting news by topic

PRIORITY, GENERAL, POP = 0, 1, 2
TOPICS_FILE = HERE / "topics.toml"


def _word_pattern(words) -> re.Pattern:
    # Whole words only ("war" must not match "Warriors"); longest first so
    # "prime minister" wins over "minister".
    alternatives = "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))
    return re.compile(rf"(?<!\w)(?:{alternatives})(?!\w)", re.IGNORECASE)


def load_topics(path: Path = TOPICS_FILE) -> dict:
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    return {
        "priority_labels": {s.lower() for s in raw["priority"]["labels"]},
        "priority_words": _word_pattern(raw["priority"]["words"]),
        "pop_labels": {s.lower() for s in raw["pop_culture"]["labels"]},
        "pop_words": _word_pattern(raw["pop_culture"]["words"]),
    }


def classify(it: dict, topics: dict) -> int:
    """PRIORITY (politics, defence, world affairs), POP (sports, celebrities,
    entertainment) or GENERAL. The site's own labels decide first, then the
    headline's words; see topics.toml."""
    labels = set()
    for tag in it.get("categories", ()):
        tag = tag.strip().lower()
        labels.add(tag)
        labels.update(part for part in tag.split("/") if part)  # Fox: "fox-news/politics"
    labels.update(part for part in urllib.parse.urlsplit(it["link"]).path.lower().split("/") if part)
    if labels & topics["priority_labels"]:
        return PRIORITY
    if labels & topics["pop_labels"]:
        return POP
    if topics["priority_words"].search(it["title"]):
        return PRIORITY
    if topics["pop_words"].search(it["title"]):
        return POP
    return GENERAL


# ---------------------------------------------------------------- choosing headlines

def _words(it: dict) -> str:
    return re.sub(r"[^a-z0-9]+", "", it["title"].lower())


def _keys(it: dict) -> tuple[str, str]:
    """What makes two headlines 'the same story': the same words, or the same address.

    A video and a podcast episode keep keys of their own, so S2's written Wire,
    its video and its audio (which share a title) are not thrown away as
    duplicates; pick_section puts them on one line instead."""
    kind = "#video" if it["video"] else "#audio" if it.get("podcast") else ""
    return (_words(it) + kind, it["link"])


def _newest_first(it: dict):
    # Dated items newest first; undated items after them, in feed order.
    return (it["when"] is None, -(it["when"].timestamp() if it["when"] else 0))


def pick_section(section: dict, results: list[dict], now: dt.datetime, seen: set,
                 topics: dict | None = None, pop_pool: list | None = None) -> list[dict]:
    """Choose a section's headlines: newest first, at most max_per_feed from each
    feed, no story already higher on the page.

    With sort_by_topic, priority headlines come before general ones, and
    pop-culture headlines are handed to pop_pool (for the bottom section)
    instead of being shown here."""
    max_age = dt.timedelta(days=section.get("max_age_days", 7))
    per_feed = section.get("max_per_feed", 4)
    limit = section.get("max_items", 12)
    by_topic = bool(section.get("sort_by_topic")) and topics is not None

    def order(it):
        return ((it.get("topic", GENERAL) if by_topic else 0), *_newest_first(it))

    pool = []
    for res in results:
        cap = res["feed"].get("max", per_feed)  # a feed may set its own, lower limit
        fresh = [it for it in res["items"] if not it["when"] or now - it["when"] <= max_age]
        if by_topic:
            for it in fresh:
                it["topic"] = classify(it, topics)
            if pop_pool is not None:
                pop_pool.append({"feed": res["feed"], "items": [it for it in fresh if it["topic"] == POP]})
                fresh = [it for it in fresh if it["topic"] != POP]
        pool.extend(sorted(fresh, key=order)[:cap])

    candidates, here = [], set()
    for it in sorted(pool, key=order):
        keys = _keys(it)
        if any(k in seen or k in here for k in keys):
            continue  # the same story already appears higher on the page
        here.update(keys)
        candidates.append(it)

    # Pieces with exactly the same title share one line (S2's Wire comes as an
    # article, a YouTube video and a podcast episode): the written piece leads,
    # or the video if there is no written one, with "Video" and "Audio" beside it.
    def rank(it):
        return 2 if it.get("podcast") else 1 if it["video"] else 0
    groups: dict[str, list] = {}
    for it in candidates:
        groups.setdefault(_words(it), []).append(it)
    merged = []
    for it in candidates:
        group = groups[_words(it)]
        lead = min(group, key=rank)
        if it is not lead:
            continue
        for other in group:
            if other is lead:
                continue
            if other["video"] and not lead["video"] and "video_link" not in lead:
                lead["video_link"] = other["link"]
                lead["video_link_id"] = other.get("video_id")
                lead["image"] = lead.get("image") or other.get("image")
            if other.get("podcast") and other.get("audio") and "audio_link" not in lead:
                lead["audio_link"] = other["audio"]
                lead["notes"] = other.get("notes", "")
        if lead.get("podcast"):
            continue  # an episode with no matching line is not shown on its own
        merged.append(lead)

    chosen = merged[:limit]
    for it in chosen:
        seen.update(_keys(it))
    return chosen


# ---------------------------------------------------------------- writing the page

def esc(s: str) -> str:
    return html.escape(s, quote=True)


def age(delta: dt.timedelta) -> str:
    minutes = max(0, int(delta.total_seconds() // 60))
    if minutes < 60:
        return f"{minutes}m"
    if minutes < 48 * 60:
        return f"{minutes // 60}h"
    return f"{minutes // 1440}d"


def _iso(when: dt.datetime) -> str:
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def _play(video_id: str | None, title: str) -> str:
    """Attributes that make the page's own player open instead of YouTube.
    The link still points at YouTube, so a Cmd-click or a page without its
    script opens the video there."""
    if not video_id:
        return ""
    return f' data-video="{esc(video_id)}" data-title="{esc(title)}"'


def render_item(it: dict, now: dt.datetime, fresh: dt.timedelta) -> str:
    is_fresh = bool(it["when"]) and now - it["when"] <= fresh
    tag = '<span class="tag">Video</span> ' if it["video"] else ""
    when = ""
    if it["when"]:
        when = f' <time datetime="{_iso(it["when"])}">{esc(age(now - it["when"]))}</time>'
    also = ""
    if it.get("video_link"):
        also = (f' <a class="tag" href="{esc(it["video_link"])}" target="_blank" rel="noopener"'
                f'{_play(it.get("video_link_id"), it["title"])}>Video</a>')
    if it.get("audio_link"):
        # Plays in the page's audio bar (or the Mac app's player); the link itself
        # is the sound file, so a Cmd-click opens it in the browser.
        also += (f' <a class="tag" href="{esc(it["audio_link"])}" target="_blank" rel="noopener"'
                 f' data-audio="{esc(it["audio_link"])}" data-title="{esc(it["title"])}">Audio</a>')
    cls = ' class="fresh"' if is_fresh else ""
    return (f'<li{cls}>{tag}'
            f'<a href="{esc(it["link"])}" target="_blank" rel="noopener"{_play(it.get("video_id"), it["title"])}>'
            f'{esc(it["title"])}</a>{also}'
            f'<span class="meta">{esc(it["source"])}{when}</span></li>')


def render_feature(it: dict) -> str:
    video_id = it.get("video_id") or it.get("video_link_id")
    link = it["link"] if it.get("video_id") else it.get("video_link") or it["link"]
    badge = '<span class="play" aria-hidden="true"></span>' if video_id else ""
    return (f'<a class="feature" href="{esc(link)}" target="_blank" rel="noopener"{_play(video_id, it["title"])}>'
            f'<img src="{esc(it["image"])}" alt="{esc(it["title"])}" loading="lazy" width="480" height="270">'
            f'{badge}</a>')


def render_section(section: dict, items: list[dict], now, fresh) -> str:
    if not items:
        body = '<p class="empty">Nothing new from these sources right now.</p>'
    else:
        feature = ""
        if section.get("feature_image"):
            # A feed marked feature = true (S2's Intel Updates) supplies the picture;
            # otherwise the newest headline that has one.
            pictured = ([it for it in items if it.get("feature") and it.get("image")]
                        or [it for it in items if it.get("image")])
            if pictured:
                feature = render_feature(pictured[0])
        body = feature + "<ul>" + "".join(render_item(it, now, fresh) for it in items) + "</ul>"
    return f'<section id="{slug(section["title"])}"><h2>{esc(section["title"])}</h2>{body}</section>'


def slug(title: str) -> str:
    """'Theology & Religion' -> 'theology-religion', for the jump links on a phone."""
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")


def render_page(config: dict, lead: list[dict], sections: list[tuple[dict, list[dict]]],
                failed: list[str], feed_count: int, now: dt.datetime,
                indicators: list[dict] | None = None, readings: tuple[str, str] = ("", "")) -> str:
    fresh = dt.timedelta(minutes=config.get("fresh_minutes", 90))
    # A tile with no figures (no FRED key, FRED down) is left off rather than shown
    # empty; with none working, the whole Economy band and its jump link go too.
    indicators = [res for res in (indicators or []) if not res["error"]]

    if lead:
        top = lead[0]
        lead_html = (f'<a class="lead{" fresh" if top["when"] and now - top["when"] <= fresh else ""}" '
                     f'href="{esc(top["link"])}" target="_blank" rel="noopener">{esc(top["title"])}</a>'
                     f'<p class="lead-meta">{esc(top["source"])}'
                     + (f' <time datetime="{_iso(top["when"])}">{esc(age(now - top["when"]))}</time>' if top["when"] else "")
                     + '</p>')
        strip_html = "<ul>" + "".join(render_item(it, now, fresh) for it in lead[1:]) + "</ul>"
    else:
        lead_html = '<p class="empty">The top story did not load this time.</p>'
        strip_html = ""

    columns = {1: [], 2: [], 3: []}
    for section, items in sections:
        columns[section.get("column", 1)].append(render_section(section, items, now, fresh))
    columns_html = "".join(f'<div class="col">{"".join(parts)}</div>' for parts in columns.values())
    # Jump links in the order the sections stack on a phone (column 1, then 2, then 3).
    in_stack_order = sorted((s for s, _ in sections), key=lambda s: s.get("column", 1))
    links = [f'<a href="#{slug(s["title"])}">{esc(s["title"])}</a>' for s in in_stack_order]
    if indicators:
        # On a phone the tiles come right after column 1's sections; the links follow suit.
        after_first_column = sum(1 for s in in_stack_order if s.get("column", 1) == 1)
        links.insert(after_first_column, '<a href="#economy">Economy</a>')
    nav_html = "".join(links)

    # The ticker's symbols go into the page as JSON for its script to read.
    # Writing "<" as < keeps the JSON from ever closing its <script> tag.
    ticker_json = json.dumps([{"proName": t["symbol"], "title": t.get("title", t["symbol"])}
                              for t in config.get("ticker", [])]).replace("<", "\\u003c")

    failed_html = ""
    if failed:
        failed_html = ("<p>Didn't load this time: " + esc(", ".join(failed)) + ".</p>")

    page = TEMPLATE.read_text(encoding="utf-8")
    for key, value in {
        "SITE_NAME": esc(config["site_name"]),
        "SHORT_NAME": esc(config.get("short_name", "Vigil")),
        "TAGLINE": esc(config.get("tagline", "")),
        "UPDATED_ISO": _iso(now),
        "UPDATED_TEXT": now.strftime("%d %b %Y, %H:%M UTC"),
        "STRIP": strip_html,
        "LEAD": lead_html,
        "COLUMNS": columns_html,
        "NAV": nav_html,
        "TICKER_JSON": ticker_json,
        "ECONOMY": render_economy(indicators or []),
        "LITURGICAL_DAY": esc(readings[0]),
        "READINGS_LINK": esc(readings[1] or config.get("readings", {}).get("link", "https://bible.usccb.org/daily-bible-reading")),
        # The faded background picture, only when its file is there.
        "BACKDROP": ('<div class="backdrop" aria-hidden="true"></div>'
                     if (OUT.parent / "backdrop.jpg").exists() else ""),
        "FAILED": failed_html,
        "FEED_COUNT": str(feed_count),
        "FRESH_MINUTES": str(int(fresh.total_seconds() // 60)),
    }.items():
        page = page.replace("{{" + key + "}}", value)
    return page


# ---------------------------------------------------------------- economy & stability tiles

FRED_CSV = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={series}&cosd={start}"
# FRED's official API. Its CSV download (above) refuses connections from GitHub's
# servers (tested 28 Nov 2026: reset or hung until timeout), but the API answers
# them. The API needs a free key from fred.stlouisfed.org, read from the
# FRED_API_KEY environment variable (a repository secret on GitHub). Without a
# key, as when building on the Mac, the CSV download is used instead.
FRED_API = ("https://api.stlouisfed.org/fred/series/observations?series_id={series}"
            "&observation_start={start}&file_type=json&api_key={key}")
SPARK_POINTS = 12  # each tile's trend line: the last 12 months, weeks, or (for daily figures) weeks


def parse_fred_csv(data: bytes) -> list[tuple[dt.date, float]]:
    """FRED's download is 'observation_date,SERIES' then one 'YYYY-MM-DD,value'
    row per observation. Days with no figure (holidays) have an empty value."""
    rows = []
    for line in data.decode("utf-8", "replace").splitlines()[1:]:
        date_text, _, value_text = line.partition(",")
        try:
            rows.append((dt.date.fromisoformat(date_text.strip()), float(value_text)))
        except ValueError:
            continue
    return rows


class MissingFredKey(Exception):
    pass


def parse_fred_json(data: bytes) -> list[tuple[dt.date, float]]:
    """The API's answer: {"observations": [{"date": "YYYY-MM-DD", "value": "4.1"}, ...]}.
    Days with no figure have the value "."."""
    rows = []
    for obs in json.loads(data).get("observations", []):
        try:
            rows.append((dt.date.fromisoformat(obs["date"]), float(obs["value"])))
        except (KeyError, TypeError, ValueError):
            continue
    return rows


def fetch_fred(series: str, start: dt.date) -> list[tuple[dt.date, float]]:
    key = os.environ.get("FRED_API_KEY", "").strip()
    if not key and os.environ.get("GITHUB_ACTIONS"):
        raise MissingFredKey()  # the CSV download would only hang there
    if key:
        return parse_fred_json(fetch(FRED_API.format(series=series, start=start.isoformat(), key=key)))
    return parse_fred_csv(fetch(FRED_CSV.format(series=series, start=start.isoformat())))


def year_over_year(rows: list[tuple[dt.date, float]]) -> list[tuple[dt.date, float]]:
    """Monthly price levels -> % change from the same month a year before."""
    by_month = {(d.year, d.month): v for d, v in rows}
    out = []
    for d, v in rows:
        before = by_month.get((d.year - 1, d.month))
        if before:
            out.append((d, (v / before - 1) * 100))
    return out


def load_indicator(ind: dict, today: dt.date) -> dict:
    """Download one FRED series and keep what its tile needs. Never raises."""
    start = today - dt.timedelta(days=3 * 365)  # enough for a year-over-year trend
    try:
        rows = fetch_fred(ind["series"], start)
    except Exception as exc:
        return {"ind": ind, "rows": [], "error": describe(exc)}
    if ind.get("transform") == "yoy":
        rows = year_over_year(rows)
    return {"ind": ind, "rows": rows, "error": None if len(rows) >= 2 else "too few figures"}


def fetch_indicators(config: dict, today: dt.date) -> list[dict]:
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        return list(pool.map(lambda ind: load_indicator(ind, today), config.get("indicator", [])))


def format_value(value: float, ind: dict) -> str:
    """4.1% / +0.25 / 48.0 / 189K, by the indicator's format."""
    decimals = ind.get("decimals", 1)
    fmt = ind.get("format", "number")
    text = f"{abs(value) / 1000:,.{decimals}f}K" if fmt == "thousands" else f"{abs(value):,.{decimals}f}"
    if fmt == "percent":
        text += "%"
    if value < 0:
        return "−" + text  # a real minus sign, the same width as the digits
    return "+" + text if fmt == "points" else text


def format_change(size: float, ind: dict) -> str:
    """How much a figure moved, without sign (the arrow gives the direction).
    A change in a percentage is in percentage points: 4.0% -> 4.1% is 0.1 pts."""
    decimals = ind.get("decimals", 1)
    fmt = ind.get("format", "number")
    if fmt == "thousands":
        return f"{size / 1000:,.{decimals}f}K"
    if fmt == "percent":
        return f"{size:,.{decimals}f} pts"
    return f"{size:,.{decimals}f}"


def _date_label(d: dt.date, frequency: str) -> str:
    if frequency == "monthly":
        return d.strftime("%b %Y")
    if frequency == "weekly":
        return "week of " + d.strftime("%b %-d")
    return d.strftime("%b %-d")


def _since(prev: dt.date, frequency: str) -> str:
    return {"monthly": "since " + prev.strftime("%b"),
            "weekly": "on the week",
            "daily": "on the day"}.get(frequency, "since last")


def spark_points(rows: list, frequency: str) -> list:
    # Daily figures are thinned to one a week, so 12 points span about 3 months.
    step = 5 if frequency == "daily" else 1
    picked = rows[::-1][::step][:SPARK_POINTS]
    return picked[::-1]


def render_sparkline(points: list, ind: dict) -> str:
    """A 12-point trend line: muted line, the latest point in the accent colour,
    and a faint zero line when the figures cross zero."""
    w, h, pad = 100, 30, 3
    values = [v for _, v in points]
    lo, hi = min(values), max(values)
    if hi == lo:
        lo, hi = lo - 1, hi + 1  # a flat series draws a flat line through the middle
    def x(i): return pad + i * (w - 2 * pad) / max(1, len(values) - 1)
    def y(v): return pad + (hi - v) * (h - 2 * pad) / (hi - lo)
    line = " ".join(f"{x(i):.1f},{y(v):.1f}" for i, v in enumerate(values))
    zero = (f'<line class="zero" x1="0" x2="{w}" y1="{y(0):.1f}" y2="{y(0):.1f}"/>'
            if lo < 0 < hi else "")
    first, last = points[0], points[-1]
    freq = ind.get("frequency", "monthly")
    summary = (f"{_date_label(first[0], freq)}: {format_value(first[1], ind)}; "
               f"{_date_label(last[0], freq)}: {format_value(last[1], ind)}")
    return (f'<svg class="spark" viewBox="0 0 {w} {h}" preserveAspectRatio="none" role="img" '
            f'aria-label="{esc(summary)}"><title>{esc(summary)}</title>{zero}'
            f'<polyline points="{line}"/>'
            f'<circle cx="{x(len(values) - 1):.1f}" cy="{y(values[-1]):.1f}" r="2.6"/></svg>')


def render_tile(res: dict) -> str:
    ind = res["ind"]
    name = f'<p class="tile-label">{esc(ind["name"])}</p>'
    if res["error"]:
        return (f'<div class="tile">{name}<p class="tile-value">—</p>'
                f'<p class="tile-note">Not available this time ({esc(res["error"])})</p></div>')
    rows, freq = res["rows"], ind.get("frequency", "monthly")
    (prev_date, prev), (date, value) = rows[-2], rows[-1]
    size = format_change(abs(value - prev), ind)
    if float(re.sub(r"[^0-9.]", "", size) or 0) == 0:  # too small to show at this many decimals
        delta, mood = "unchanged " + _since(prev_date, freq), "flat"
    else:
        rose = value > prev
        up_is = ind.get("up_is", "neutral")
        mood = "flat" if up_is == "neutral" else ("good" if rose == (up_is == "good") else "bad")
        delta = f"{'▲' if rose else '▼'} {size} {_since(prev_date, freq)}"
        if mood != "flat":
            delta += " · " + ("better" if mood == "good" else "worse")  # not by colour alone
    return (f'<div class="tile">{name}'
            f'<p class="tile-value">{esc(format_value(value, ind))}</p>'
            f'<p class="tile-delta {mood}">{esc(delta)}</p>'
            f'{render_sparkline(spark_points(rows, freq), ind)}'
            f'<p class="tile-note"><span class="tile-date">{esc(_date_label(date, freq))}</span> · '
            f'{esc(ind.get("note", ""))}</p></div>')


def render_economy(indicators: list[dict]) -> str:
    if not indicators:
        return ""
    tiles = "".join(render_tile(res) for res in indicators)
    return ('<section class="economy" id="economy"><h2>Economy &amp; Stability</h2>'
            f'<div class="tiles">{tiles}</div>'
            '<p class="economy-source">Figures: FRED, Federal Reserve Bank of St. Louis, as of each '
            'rebuild. Green and orange mark changes usually read as better or worse.</p></section>')


# ---------------------------------------------------------------- today's readings

def todays_readings(config: dict, now: dt.datetime, items: list[dict] | None = None) -> tuple[str, str]:
    """(name of today in the Church's calendar, link to today's readings).

    Taken from the USCCB's readings feed: the entry dated today in US Eastern
    time, the USCCB's own day. Only the day's name and link are used; the
    reading texts are the USCCB's and stay on their page."""
    cfg = config.get("readings")
    if not cfg:
        return "", ""
    if items is None:
        try:
            items = parse_feed(fetch(cfg["feed"]))
        except Exception:
            return "", cfg["link"]
    from zoneinfo import ZoneInfo
    eastern = ZoneInfo("America/New_York")
    today = now.astimezone(eastern).date()
    for it in items:
        if it["when"] and it["when"].astimezone(eastern).date() == today:
            return it["title"], it["link"]
    return "", cfg["link"]


# ---------------------------------------------------------------- material for the Claude buttons

PROMPTS = HERE / "prompts.toml"


def digest_text(lead: list[dict], sections: list, indicators: list[dict], now: dt.datetime) -> str:
    """Everything the page gathered, as plain text for Claude: one line per
    headline (outlet, age, link) with the outlet's own summary under it."""
    def line(it: dict) -> str:
        when = f"{age(now - it['when'])} ago" if it["when"] else "undated"
        text = f"- {it['title']} ({it['source']}, {when}) {it['link']}"
        if it.get("video"):
            text += " [video]"
        if it.get("notes") and it["when"] and now - it["when"] <= dt.timedelta(days=4):
            # The full text of a recent S2 brief, indented so it reads as part of this item.
            text += "\n  Full text of this brief:\n" + "\n".join("    " + line for line in it["notes"].splitlines())
        elif it.get("summary") and it["summary"] != it["title"]:
            text += f"\n  {it['summary']}"
        return text

    out = [f"The Vigil, gathered {now:%Y-%m-%d %H:%M} UTC.", ""]
    if lead:
        out += ["## Leading stories (in Google News's order)", *map(line, lead), ""]
    for section, items in sections:
        if items:
            out += [f"## {section['title']}", *map(line, items), ""]
    good = [res for res in indicators if not res["error"]]
    if good:
        out.append("## Economic indicators (FRED, St. Louis Fed)")
        for res in good:
            ind, freq = res["ind"], res["ind"].get("frequency", "monthly")
            (prev_date, prev), (date, value) = res["rows"][-2], res["rows"][-1]
            out.append(f"- {ind['name']}: {format_value(value, ind)} ({_date_label(date, freq)}); "
                       f"previous {format_value(prev, ind)} ({_date_label(prev_date, freq)}). {ind.get('note', '')}")
        out.append("")
    return "\n".join(out)


def write_ask(digest: str, now: dt.datetime) -> None:
    """site/ask.json: the material plus the instructions for each Claude button.
    The Mac app fetches it when a button is pressed (see mac/main.swift)."""
    if not PROMPTS.exists():
        return
    prompts = tomllib.loads(PROMPTS.read_text(encoding="utf-8"))
    data = {
        "built": _iso(now),
        "model": prompts.get("model", "claude-opus-5-5"),
        "effort": prompts.get("effort", "high"),
        "tasks": prompts.get("task", {}),
        "digest": digest,
    }
    (OUT.parent / "ask.json").write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def write_manifest(config: dict) -> None:
    """The web app manifest tells a phone or computer how to install the page as
    an app: its name, icon, and that it opens in its own window."""
    manifest = {
        "name": config["site_name"],
        "short_name": config.get("short_name", "Vigil"),
        "description": config.get("tagline", ""),
        "start_url": "./",
        "scope": "./",
        "display": "standalone",
        "background_color": "#ffffff",
        "theme_color": "#ffffff",
        "icons": [
            {"src": "icons/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
            {"src": "icons/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
            {"src": "icons/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
    }
    (OUT.parent / "manifest.webmanifest").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- main

def all_feeds(config: dict) -> list[dict]:
    feeds = [config["lead"]] if "lead" in config else []
    for section in config["section"]:
        feeds.extend(section.get("feeds", []))  # the pop-culture section has none of its own
    return feeds


def _download(url: str):
    try:
        return fetch(url)
    except Exception as exc:  # handed to load_feed, which reports it
        return exc


def fetch_all(config: dict) -> list[dict]:
    """Download every feed address once (in parallel: 50 one after another would
    take minutes), then parse it for each feed entry that uses it. S2's YouTube
    feed, for one, is listed three times with different title filters."""
    feeds = all_feeds(config)
    urls = list(dict.fromkeys(f["url"] for f in feeds))
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
        downloaded = dict(zip(urls, pool.map(_download, urls)))
    skip = tuple(config.get("skip_titles_containing", ()))
    return [load_feed(f, skip, downloaded[f["url"]]) for f in feeds]


def check(config: dict) -> int:
    now = dt.datetime.now(UTC)
    results = fetch_all(config)
    bad = 0
    for res in results:
        name = res["feed"]["name"]
        if res["error"]:
            bad += 1
            print(f"FAIL  {name:28} {res['error']}")
            continue
        items = res["items"]
        dated = [it["when"] for it in items if it["when"]]
        newest = age(now - max(dated)) if dated else "no dates"
        first = items[0]["title"][:60] if items else "(no items)"
        status = "ok  " if items else "EMPTY"
        bad += 0 if items else 1
        ads = f", {res['ads']} ads left out" if res["ads"] else ""
        print(f"{status}  {name:28} {len(items):3} items, newest {newest:>8}{ads}  | {first}")
    print(f"\n{len(results) - bad} of {len(results)} feeds working; "
          f"{sum(r['ads'] for r in results)} ads left out")
    return 0


def build(config: dict) -> int:
    now = dt.datetime.now(UTC).replace(microsecond=0)
    feeds = all_feeds(config)
    results = fetch_all(config)
    by_index = iter(results)
    seen: set = set()

    topics = load_topics() if TOPICS_FILE.exists() else None
    lead: list[dict] = []
    if "lead" in config:
        candidates = next(by_index)["items"]
        if topics:
            # The big headline is Google's highest-ranked politics or defence story;
            # pop culture never leads. Within each kind Google's order is kept.
            for it in candidates:
                it["topic"] = classify(it, topics)
            candidates = sorted((it for it in candidates if it["topic"] != POP), key=lambda it: it["topic"])
        lead = candidates[: 1 + config["lead"].get("extra", 4)]
        for it in lead:
            seen.update(_keys(it))

    per_section = [[next(by_index) for _ in s.get("feeds", [])] for s in config["section"]]
    picked: list = [None] * len(per_section)
    pop_pool: list = []
    # News sections first, so the pop-culture section can then show what they moved out.
    for i, section in enumerate(config["section"]):
        if not section.get("collect_pop_culture"):
            picked[i] = pick_section(section, per_section[i], now, seen, topics, pop_pool)
    for i, section in enumerate(config["section"]):
        if section.get("collect_pop_culture"):
            picked[i] = pick_section(section, pop_pool, now, seen)
    sections = list(zip(config["section"], picked))

    # Name each broken feed once, though S2's YouTube feed appears three times.
    failed = list(dict.fromkeys(r["feed"]["name"] for r in results if r["error"]))
    feed_count = len({f["url"] for f in feeds})
    shown = len(lead) + sum(len(items) for _, items in sections)
    if shown < 10:
        # Almost nothing loaded (no internet?). Keep the last good page instead.
        print(f"Only {shown} headlines loaded; not writing the page.", file=sys.stderr)
        return 1

    OUT.parent.mkdir(exist_ok=True)
    write_manifest(config)
    tmp = OUT.with_suffix(".tmp")
    indicators = fetch_indicators(config, now.date())
    write_ask(digest_text(lead, sections, indicators, now), now)
    readings = todays_readings(config, now)
    tmp.write_text(render_page(config, lead, sections, failed, feed_count, now, indicators, readings),
                   encoding="utf-8")
    tmp.replace(OUT)  # swap in whole, so a half-written page is never served
    print(f"Wrote {OUT.relative_to(HERE)}: {shown} headlines from {feed_count} feeds"
          f" ({len(failed)} failed); {sum(r['ads'] for r in results)} ads left out."
          + (f" Failed: {', '.join(failed)}" if failed else ""))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="test every feed and write nothing")
    args = parser.parse_args()
    config = tomllib.loads(CONFIG.read_text(encoding="utf-8"))
    return check(config) if args.check else build(config)


if __name__ == "__main__":
    sys.exit(main())
