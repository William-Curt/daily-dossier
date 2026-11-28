#!/usr/bin/env python3
"""Build the Daily Dossier headline page.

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
import re
import socket
import sys
import tomllib
import functools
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
USER_AGENT = "Mozilla/5.0 (compatible; DailyDossier/1.0; personal feed reader)"
TIMEOUT_S = 20
MAX_BYTES = 8_000_000  # anything bigger than this is not a feed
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
            if name in ("title", *_DATE_FIELDS) and name not in fields:
                fields[name] = "".join(child.itertext())
            elif name == "category":  # RSS: <category>Deals</category>; Atom: <category term="Deals"/>
                value = (child.get("term") or child.text or "").strip()
                if value:
                    categories.append(value)
        title = clean_text(fields.get("title", ""))
        link = _item_link(el)
        if not title or not link or not link.startswith(("https://", "http://")):
            continue
        when = None
        for key in _DATE_FIELDS:
            when = parse_date(fields.get(key))
            if when:
                break
        items.append({"title": title, "link": link, "when": when, "image": _item_image(el),
                      "categories": categories})
    return items


def describe(exc: Exception) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        return f"HTTP {exc.code}"
    if isinstance(exc, urllib.error.URLError):
        return f"could not connect ({exc.reason})"
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return "timed out"
    if isinstance(exc, ET.ParseError):
        return "not a readable feed"
    return f"{type(exc).__name__}: {exc}"


def load_feed(feed: dict, skip_words=()) -> dict:
    """Fetch and parse one feed, leaving out its ads.

    Never raises: one broken feed must not stop the page."""
    try:
        items = parse_feed(fetch(feed["url"]))
    except Exception as exc:  # network trouble, bad XML, odd servers: skip it this time
        return {"feed": feed, "items": [], "error": describe(exc), "ads": 0}
    kept = [it for it in items if not is_ad(it, skip_words)]
    ads = len(items) - len(kept)
    items = kept
    for it in items:
        it["source"] = feed["name"]
        it["video"] = feed.get("video", False) or "youtube.com/watch" in it["link"]
        if feed.get("source_from_title"):
            # Google News titles end with the outlet: "Headline - Outlet Name"
            head, sep, tail = it["title"].rpartition(" - ")
            if sep and head and tail:
                it["title"], it["source"] = head, tail
    if feed.get("skip_shorts"):
        items = [it for it in items if "/shorts/" not in it["link"]]
    return {"feed": feed, "items": items, "error": None, "ads": ads}


# ---------------------------------------------------------------- choosing headlines

def _words(it: dict) -> str:
    return re.sub(r"[^a-z0-9]+", "", it["title"].lower())


def _keys(it: dict) -> tuple[str, str]:
    """What makes two headlines 'the same story': the same words, or the same address.

    A video keeps its own key, so S2's written Wire and the video of it
    (which share a title) are not thrown away as duplicates; pick_section
    puts them on one line instead."""
    return (_words(it) + ("#video" if it["video"] else ""), it["link"])


def _newest_first(it: dict):
    # Dated items newest first; undated items after them, in feed order.
    return (it["when"] is None, -(it["when"].timestamp() if it["when"] else 0))


def pick_section(section: dict, results: list[dict], now: dt.datetime, seen: set) -> list[dict]:
    max_age = dt.timedelta(days=section.get("max_age_days", 7))
    per_feed = section.get("max_per_feed", 4)
    limit = section.get("max_items", 12)
    pool = []
    for res in results:
        cap = res["feed"].get("max", per_feed)  # a feed may set its own, lower limit
        fresh = [it for it in res["items"] if not it["when"] or now - it["when"] <= max_age]
        pool.extend(sorted(fresh, key=_newest_first)[:cap])

    candidates, here = [], set()
    for it in sorted(pool, key=_newest_first):
        keys = _keys(it)
        if any(k in seen or k in here for k in keys):
            continue  # the same story already appears higher on the page
        here.update(keys)
        candidates.append(it)

    # A video titled exactly like a written piece in this section (S2's Wire and
    # its video) becomes a "Video" link on the written piece's line.
    written = {_words(it): it for it in candidates if not it["video"]}
    merged = []
    for it in candidates:
        twin = written.get(_words(it)) if it["video"] else None
        if twin is not None and "video_link" not in twin:
            twin["video_link"] = it["link"]
            twin["image"] = twin.get("image") or it.get("image")
            continue
        merged.append(it)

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


def render_item(it: dict, now: dt.datetime, fresh: dt.timedelta) -> str:
    is_fresh = bool(it["when"]) and now - it["when"] <= fresh
    tag = '<span class="tag">Video</span> ' if it["video"] else ""
    when = ""
    if it["when"]:
        when = f' <time datetime="{_iso(it["when"])}">{esc(age(now - it["when"]))}</time>'
    also = ""
    if it.get("video_link"):
        also = f' <a class="tag" href="{esc(it["video_link"])}" target="_blank" rel="noopener">Video</a>'
    cls = ' class="fresh"' if is_fresh else ""
    return (f'<li{cls}>{tag}'
            f'<a href="{esc(it["link"])}" target="_blank" rel="noopener">{esc(it["title"])}</a>{also}'
            f'<span class="meta">{esc(it["source"])}{when}</span></li>')


def render_feature(it: dict) -> str:
    return (f'<a class="feature" href="{esc(it["link"])}" target="_blank" rel="noopener">'
            f'<img src="{esc(it["image"])}" alt="" loading="lazy" width="480" height="270"></a>')


def render_section(section: dict, items: list[dict], now, fresh) -> str:
    if not items:
        body = '<p class="empty">Nothing new from these sources right now.</p>'
    else:
        feature = ""
        if section.get("feature_image"):
            first_with_image = next((it for it in items if it.get("image")), None)
            if first_with_image:
                feature = render_feature(first_with_image)
        body = feature + "<ul>" + "".join(render_item(it, now, fresh) for it in items) + "</ul>"
    return f'<section id="{slug(section["title"])}"><h2>{esc(section["title"])}</h2>{body}</section>'


def slug(title: str) -> str:
    """'Theology & Religion' -> 'theology-religion', for the jump links on a phone."""
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")


def render_page(config: dict, lead: list[dict], sections: list[tuple[dict, list[dict]]],
                failed: list[str], feed_count: int, now: dt.datetime) -> str:
    fresh = dt.timedelta(minutes=config.get("fresh_minutes", 90))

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
    nav_html = "".join(f'<a href="#{slug(s["title"])}">{esc(s["title"])}</a>' for s in in_stack_order)

    failed_html = ""
    if failed:
        failed_html = ("<p>Didn't load this time: " + esc(", ".join(failed)) + ".</p>")

    page = TEMPLATE.read_text(encoding="utf-8")
    for key, value in {
        "SITE_NAME": esc(config["site_name"]),
        "SHORT_NAME": esc(config.get("short_name", "Dossier")),
        "TAGLINE": esc(config.get("tagline", "")),
        "UPDATED_ISO": _iso(now),
        "UPDATED_TEXT": now.strftime("%d %b %Y, %H:%M UTC"),
        "STRIP": strip_html,
        "LEAD": lead_html,
        "COLUMNS": columns_html,
        "NAV": nav_html,
        "FAILED": failed_html,
        "FEED_COUNT": str(feed_count),
        "FRESH_MINUTES": str(int(fresh.total_seconds() // 60)),
    }.items():
        page = page.replace("{{" + key + "}}", value)
    return page


def write_manifest(config: dict) -> None:
    """The web app manifest tells a phone or computer how to install the page as
    an app: its name, icon, and that it opens in its own window."""
    manifest = {
        "name": config["site_name"],
        "short_name": config.get("short_name", "Dossier"),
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
        feeds.extend(section["feeds"])
    return feeds


def fetch_all(config: dict) -> list[dict]:
    # Fetch in parallel: 50 feeds one after another would take minutes.
    load = functools.partial(load_feed, skip_words=tuple(config.get("skip_titles_containing", ())))
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
        return list(pool.map(load, all_feeds(config)))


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

    lead: list[dict] = []
    if "lead" in config:
        lead_res = next(by_index)
        lead = lead_res["items"][: 1 + config["lead"].get("extra", 4)]  # Google's own order
        for it in lead:
            seen.update(_keys(it))

    sections = []
    for section in config["section"]:
        section_results = [next(by_index) for _ in section["feeds"]]
        sections.append((section, pick_section(section, section_results, now, seen)))

    failed = [r["feed"]["name"] for r in results if r["error"] or not r["items"]]
    shown = len(lead) + sum(len(items) for _, items in sections)
    if shown < 10:
        # Almost nothing loaded (no internet?). Keep the last good page instead.
        print(f"Only {shown} headlines loaded; not writing the page.", file=sys.stderr)
        return 1

    OUT.parent.mkdir(exist_ok=True)
    write_manifest(config)
    tmp = OUT.with_suffix(".tmp")
    tmp.write_text(render_page(config, lead, sections, failed, len(feeds), now), encoding="utf-8")
    tmp.replace(OUT)  # swap in whole, so a half-written page is never served
    print(f"Wrote {OUT.relative_to(HERE)}: {shown} headlines from {len(feeds) - len(failed)} "
          f"of {len(feeds)} feeds; {sum(r['ads'] for r in results)} ads left out."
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
