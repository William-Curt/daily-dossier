"""Tests for build.py. Run from the project folder:  python3 -m unittest

The sample feeds below are small hand-written copies of the three shapes the
real feeds use (RSS 2.0, Atom, YouTube's Atom with Media RSS), so the tests
need no internet."""

import datetime as dt
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import build  # noqa: E402

UTC = dt.timezone.utc
NOW = dt.datetime(2026, 11, 27, 18, 0, tzinfo=UTC)

RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/" xmlns:dc="http://purl.org/dc/elements/1.1/">
<channel><title>Example News</title><link>https://example.com/</link>
  <item>
    <title>Storm &amp;amp; floods hit &lt;b&gt;coast&lt;/b&gt;</title>
    <link>https://example.com/storm</link>
    <pubDate>Fri, 27 Nov 2026 17:30:00 GMT</pubDate>
    <media:content url="https://example.com/storm.jpg" medium="image"/>
  </item>
  <item>
    <title>Only a guid</title>
    <guid isPermaLink="true">https://example.com/guid-only</guid>
    <dc:date>2026-11-26T09:00:00Z</dc:date>
  </item>
  <item><title>No link at all</title></item>
  <item><title>Bad scheme</title><link>javascript:alert(1)</link></item>
</channel></rss>"""

ATOM = b"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Example Blog</title>
  <link rel="self" href="https://blog.example.org/feed"/>
  <entry>
    <title type="html">Kant &amp;amp; the &lt;i&gt;a priori&lt;/i&gt;</title>
    <link rel="replies" href="https://blog.example.org/kant#comments"/>
    <link rel="alternate" href="https://blog.example.org/kant"/>
    <updated>2026-11-27T12:00:00Z</updated>
    <published>2026-11-20T08:00:00+01:00</published>
  </entry>
</feed>"""

YOUTUBE = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns:media="http://search.yahoo.com/mrss/" xmlns="http://www.w3.org/2005/Atom">
 <title>Some Channel</title>
 <entry>
  <yt:videoId>abc123DEF45</yt:videoId>
  <title>The Wire - November 27, 2026</title>
  <link rel="alternate" href="https://www.youtube.com/watch?v=abc123DEF45"/>
  <published>2026-11-27T17:00:00+00:00</published>
  <media:group>
   <media:content url="https://www.youtube.com/v/abc123DEF45?version=3" type="application/x-shockwave-flash"/>
   <media:thumbnail url="https://i1.ytimg.com/vi/abc123DEF45/hqdefault.jpg" width="480" height="360"/>
  </media:group>
 </entry>
 <entry>
  <title>A short clip</title>
  <link rel="alternate" href="https://www.youtube.com/shorts/zzz"/>
  <published>2026-11-27T16:00:00+00:00</published>
 </entry>
</feed>"""


def item(title, link, hours_ago, video=False, source="Src", image=None):
    when = NOW - dt.timedelta(hours=hours_ago) if hours_ago is not None else None
    return {"title": title, "link": link, "when": when, "video": video, "source": source, "image": image}


class ParseFeeds(unittest.TestCase):
    def test_rss(self):
        items = build.parse_feed(RSS)
        self.assertEqual([i["title"] for i in items], ["Storm & floods hit coast", "Only a guid"])
        self.assertEqual(items[0]["link"], "https://example.com/storm")
        self.assertEqual(items[0]["when"], dt.datetime(2026, 11, 27, 17, 30, tzinfo=UTC))
        self.assertEqual(items[0]["image"], "https://example.com/storm.jpg")
        self.assertEqual(items[1]["link"], "https://example.com/guid-only")
        self.assertEqual(items[1]["when"], dt.datetime(2026, 11, 26, 9, 0, tzinfo=UTC))

    def test_atom_prefers_alternate_link_and_published_date(self):
        [entry] = build.parse_feed(ATOM)
        self.assertEqual(entry["title"], "Kant & the a priori")
        self.assertEqual(entry["link"], "https://blog.example.org/kant")
        self.assertEqual(entry["when"], dt.datetime(2026, 11, 20, 7, 0, tzinfo=UTC))

    def test_youtube_thumbnail_and_video_flag(self):
        items = build.parse_feed(YOUTUBE)
        self.assertEqual(items[0]["image"], "https://i1.ytimg.com/vi/abc123DEF45/hqdefault.jpg")

    def test_load_feed_marks_videos_and_drops_shorts(self):
        original = build.fetch
        build.fetch = lambda url: YOUTUBE
        try:
            res = build.load_feed({"name": "Chan", "url": "https://x", "skip_shorts": True})
        finally:
            build.fetch = original
        self.assertIsNone(res["error"])
        self.assertEqual([i["title"] for i in res["items"]], ["The Wire - November 27, 2026"])
        self.assertTrue(res["items"][0]["video"])
        self.assertEqual(res["items"][0]["source"], "Chan")

    def test_load_feed_splits_google_news_source(self):
        original = build.fetch
        build.fetch = lambda url: (b'<rss><channel><item><title>Big story - Some Outlet</title>'
                                   b'<link>https://news.example/a</link></item></channel></rss>')
        try:
            res = build.load_feed({"name": "Google News", "url": "https://x", "source_from_title": True})
        finally:
            build.fetch = original
        self.assertEqual((res["items"][0]["title"], res["items"][0]["source"]), ("Big story", "Some Outlet"))

    def test_broken_feed_is_reported_not_raised(self):
        original = build.fetch
        build.fetch = lambda url: b"<html>not a feed"
        try:
            res = build.load_feed({"name": "Broken", "url": "https://x"})
        finally:
            build.fetch = original
        self.assertEqual(res["items"], [])
        self.assertEqual(res["error"], "not a readable feed")

    def test_dates(self):
        self.assertEqual(build.parse_date("Fri, 27 Nov 2026 14:03:00 -0500"), dt.datetime(2026, 11, 27, 19, 3, tzinfo=UTC))
        self.assertEqual(build.parse_date("2026-11-27T14:03:00Z"), dt.datetime(2026, 11, 27, 14, 3, tzinfo=UTC))
        self.assertIsNone(build.parse_date("sometime last week"))
        self.assertIsNone(build.parse_date(""))


class LeaveOutAds(unittest.TestCase):
    """The markers here are the ones the real feeds used on 27 Nov 2026."""

    def ad(self, title="Headline", link="https://site.example/news/story", categories=()):
        return build.is_ad({"title": title, "link": link, "categories": list(categories)},
                           skip_words=("Blipshift",))

    def test_marked_ads_are_caught(self):
        self.assertTrue(self.ad(link="https://nypost.com/shopping/black-friday-headphones-deals-2026/"))
        self.assertTrue(self.ad(link="https://nypost.com/2026/11/27/shopping/save-75-with-vpn/"))
        self.assertTrue(self.ad(categories=["fnc", "fox-news/health", "fox-news/columns/holiday-gift-guide"]))
        self.assertTrue(self.ad(categories=["fox-news/deals/gift"]))
        self.assertTrue(self.ad(categories=["News", "Accessories", "Deals", "The Garage"]))  # The Drive
        self.assertTrue(self.ad(categories=["Sponsored Content"]))  # Breaking Defense
        self.assertTrue(self.ad(title="Hit the Gas on Holiday Shopping With Our Final BLIPSHIFT Sale"))

    def test_news_about_shopping_and_deals_is_kept(self):
        self.assertFalse(self.ad(title="Black Friday Deals and Holiday Sales Are Big Money for Influencers",
                                 categories=["Advertising and Marketing", "E-Commerce", "Shopping and Retail", "Gifts"]))
        self.assertFalse(self.ad(title="BAE Hägglunds lands record $6B deal for 400+ CV90s"))
        self.assertFalse(self.ad(link="https://www.caranddriver.com/shopping-advice/a74532122/gooseneck-hitch-explained/"))
        self.assertFalse(self.ad(title="At $17,000, Is This LS-Swapped 2001 BMW M3 A Black Friday Bargain?",
                                 categories=["News", "Nice Price or No Dice"]))

    def test_load_feed_leaves_ads_out_and_counts_them(self):
        original = build.fetch
        build.fetch = lambda url: (
            b'<rss><channel>'
            b'<item><title>Real story</title><link>https://nypost.com/2026/11/27/us-news/real/</link></item>'
            b'<item><title>50% off boots</title><link>https://nypost.com/shopping/boots/</link></item>'
            b'<item><title>Gift ideas</title><link>https://foxnews.com/health/gifts</link>'
            b'<category>fox-news/deals</category></item>'
            b'</channel></rss>')
        try:
            res = build.load_feed({"name": "Paper", "url": "https://x"})
        finally:
            build.fetch = original
        self.assertEqual([i["title"] for i in res["items"]], ["Real story"])
        self.assertEqual(res["ads"], 2)


class PickHeadlines(unittest.TestCase):
    def section(self, **kw):
        return {"title": "T", "max_items": 10, "max_per_feed": 2, "max_age_days": 2, **kw}

    def test_newest_first_with_per_feed_cap_and_age_limit(self):
        results = [
            {"feed": {"name": "A"}, "items": [item("a1", "https://a/1", 1), item("a2", "https://a/2", 2), item("a3", "https://a/3", 3)]},
            {"feed": {"name": "B", "max": 1}, "items": [item("b1", "https://b/1", 0.5), item("b2", "https://b/2", 0.6)]},
            {"feed": {"name": "C"}, "items": [item("old", "https://c/1", 72), item("undated", "https://c/2", None)]},
        ]
        chosen = build.pick_section(self.section(), results, NOW, set())
        self.assertEqual([i["title"] for i in chosen], ["b1", "a1", "a2", "undated"])

    def test_story_already_on_page_is_skipped(self):
        seen = set(build._keys(item("Same Story!", "https://elsewhere", 1)))
        results = [{"feed": {"name": "A"}, "items": [item("same story", "https://a/1", 1), item("other", "https://a/2", 2)]}]
        chosen = build.pick_section(self.section(), results, NOW, seen)
        self.assertEqual([i["title"] for i in chosen], ["other"])

    def test_video_of_a_written_piece_shares_its_line(self):
        results = [
            {"feed": {"name": "Site"}, "items": [item("The Wire - Nov 27", "https://s2/w27", 2)]},
            {"feed": {"name": "Tube"}, "items": [
                item("The Wire - Nov 27", "https://yt/w27", 1, video=True, image="https://img/w27.jpg"),
                item("Field report", "https://yt/fr", 3, video=True)]},
        ]
        chosen = build.pick_section(self.section(), results, NOW, set())
        self.assertEqual([i["title"] for i in chosen], ["The Wire - Nov 27", "Field report"])
        self.assertEqual(chosen[0]["video_link"], "https://yt/w27")
        self.assertEqual(chosen[0]["image"], "https://img/w27.jpg")


class RenderPage(unittest.TestCase):
    def test_titles_and_links_are_escaped(self):
        html = build.render_item(item('<script>x</script> "quoted"', 'https://a/?q=1&r="2"', 0.2), NOW,
                                 dt.timedelta(minutes=30))
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn('href="https://a/?q=1&amp;r=&quot;2&quot;"', html)
        self.assertIn('class="fresh"', html)

    def test_ages(self):
        self.assertEqual(build.age(dt.timedelta(minutes=5)), "5m")
        self.assertEqual(build.age(dt.timedelta(hours=5)), "5h")
        self.assertEqual(build.age(dt.timedelta(days=3)), "3d")

    def test_whole_page_has_no_leftover_placeholders(self):
        config = {"site_name": "Test Sheet", "fresh_minutes": 30}
        sections = [({"title": "One", "column": 1}, [item("x", "https://x", 1)]),
                    ({"title": "Two", "column": 3}, [])]
        page = build.render_page(config, [item("Lead", "https://lead", 0.1)], sections, ["Dead Feed"], 3, NOW)
        self.assertNotIn("{{", page)
        self.assertIn("Test Sheet", page)
        self.assertIn("Dead Feed", page)
        self.assertIn("Nothing new from these sources", page)

    def test_ticker_symbols_cannot_close_their_script_tag(self):
        config = {"site_name": "T", "ticker": [{"symbol": "X:Y", "title": "</script><b>"}]}
        page = build.render_page(config, [], [], [], 0, NOW)
        self.assertNotIn("</script><b>", page)
        self.assertIn("\\u003c/script>\\u003cb>", page)


class Videos(unittest.TestCase):
    def test_youtube_id(self):
        self.assertEqual(build.youtube_id("https://www.youtube.com/watch?v=abc123DEF45"), "abc123DEF45")
        self.assertEqual(build.youtube_id("https://www.youtube.com/watch?feature=x&v=abc123DEF45"), "abc123DEF45")
        self.assertIsNone(build.youtube_id("https://www.youtube.com/shorts/abc123DEF45"))
        self.assertIsNone(build.youtube_id("https://example.com/watch?v=abc123DEF45"))

    def test_video_headlines_open_the_page_player(self):
        it = item("Intel Update: Nov. 21", "https://www.youtube.com/watch?v=abc123DEF45", 1, video=True)
        it["video_id"] = "abc123DEF45"
        html = build.render_item(it, NOW, dt.timedelta(minutes=30))
        self.assertIn('data-video="abc123DEF45"', html)
        self.assertIn('data-title="Intel Update: Nov. 21"', html)
        self.assertIn('href="https://www.youtube.com/watch?v=abc123DEF45"', html)  # Cmd-click still works

    def test_section_picture_comes_from_the_feature_feed(self):
        wire = item("The Wire", "https://s2/w", 1, image="https://img/wire.jpg")
        update = item("Intel Update", "https://www.youtube.com/watch?v=abc123DEF45", 50, video=True,
                      image="https://img/update.jpg")
        update["feature"], update["video_id"] = True, "abc123DEF45"
        html = build.render_section({"title": "S2", "feature_image": True}, [wire, update], NOW,
                                    dt.timedelta(minutes=30))
        self.assertIn('class="feature" href="https://www.youtube.com/watch?v=abc123DEF45"', html)
        self.assertIn('class="play"', html)

    def test_title_filters(self):
        original = build.fetch
        build.fetch = lambda url: YOUTUBE
        try:
            only = build.load_feed({"name": "S2", "url": "x", "only_titles": ["the wire"]})
            skip = build.load_feed({"name": "S2", "url": "x", "skip_titles": ["The Wire"]})
        finally:
            build.fetch = original
        self.assertEqual([i["title"] for i in only["items"]], ["The Wire - November 27, 2026"])
        self.assertEqual([i["title"] for i in skip["items"]], ["A short clip"])


class Topics(unittest.TestCase):
    topics = build.load_topics()

    def kind(self, title, link="https://news.example/2026/11/27/story", categories=()):
        return build.classify({"title": title, "link": link, "categories": list(categories)}, self.topics)

    def test_site_labels_decide_first(self):
        self.assertEqual(self.kind("Rulings hurt them", "https://www.nytimes.com/2026/11/27/us/politics/x.html"),
                         build.PRIORITY)
        self.assertEqual(self.kind("Trump attends the game", "https://nypost.com/2026/11/27/sports/x/"), build.POP)
        self.assertEqual(self.kind("Captains refuse handshakes", categories=["fox-news/outkick-sports"]), build.POP)

    def test_broad_buckets_leave_it_to_the_headline(self):
        self.assertEqual(self.kind("15 hospitalized in food poisoning",
                                   "https://thehill.com/homenews/state-watch/123-food/"), build.GENERAL)
        self.assertEqual(self.kind("Air crash at Reagan National", categories=["fox-news/travel"]), build.GENERAL)

    def test_headline_words(self):
        self.assertEqual(self.kind("Ukraine submits Black Sea ceasefire offer"), build.PRIORITY)
        self.assertEqual(self.kind("Steelers lose star quarterback"), build.POP)
        self.assertEqual(self.kind("Warriors receive good Steph Curry news"), build.GENERAL)  # not "war"

    def test_politics_first_and_pop_culture_handed_on(self):
        results = [{"feed": {"name": "A"}, "items": [
            item("Storm floods the coast", "https://a/1", 0.5),
            item("NFL star traded", "https://a/2", 0.6),
            item("Senate passes defense bill", "https://a/3", 3)]}]
        pop = []
        chosen = build.pick_section({"title": "T", "max_per_feed": 5, "max_age_days": 2, "sort_by_topic": True},
                                    results, NOW, set(), self.topics, pop)
        self.assertEqual([i["title"] for i in chosen], ["Senate passes defense bill", "Storm floods the coast"])
        self.assertEqual([i["title"] for i in pop[0]["items"]], ["NFL star traded"])


PODCAST = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd" xmlns:content="http://purl.org/rss/1.0/modules/content/">
<channel><title>S2 Underground</title>
  <item>
    <title>The Wire - November 27, 2026</title>
    <description><![CDATA[<p>//The Wire//1700Z November 27, 2026//<br/>&nbsp;//ROUTINE//<br/>-International Events-</p>]]></description>
    <enclosure url="https://www.buzzsprout.com/868255/episodes/1-the-wire.mp3" length="2466749" type="audio/mpeg"/>
    <guid isPermaLink="false">Buzzsprout-1</guid>
    <pubDate>Fri, 27 Nov 2026 12:00:00 -0500</pubDate>
  </item>
</channel></rss>"""


class PodcastAudio(unittest.TestCase):
    def test_episode_without_a_page_uses_its_sound_file(self):
        original = build.fetch
        build.fetch = lambda url: PODCAST
        try:
            res = build.load_feed({"name": "S2", "url": "x", "podcast": True})
        finally:
            build.fetch = original
        [ep] = res["items"]
        self.assertEqual(ep["link"], "https://www.buzzsprout.com/868255/episodes/1-the-wire.mp3")
        self.assertEqual(ep["audio"], ep["link"])
        self.assertTrue(ep["podcast"])
        self.assertEqual(ep["notes"], "//The Wire//1700Z November 27, 2026//\n//ROUTINE//\n-International Events-")

    def test_brief_video_and_audio_share_one_line(self):
        written = item("The Wire - Nov 27", "https://s2/w27", 2)
        video = item("The Wire - Nov 27", "https://www.youtube.com/watch?v=abc123DEF45", 1, video=True)
        video["video_id"] = "abc123DEF45"
        audio = item("The Wire - Nov 27", "https://pod/w27.mp3", 3)
        audio.update(podcast=True, audio="https://pod/w27.mp3", notes="//The Wire//")
        lonely = item("An episode with no line", "https://pod/x.mp3", 1)
        lonely.update(podcast=True, audio="https://pod/x.mp3")
        results = [{"feed": {"name": n}, "items": [i]} for n, i in
                   (("Site", written), ("Tube", video), ("Pod", audio), ("Pod2", lonely))]
        chosen = build.pick_section({"title": "S2", "max_per_feed": 5, "max_age_days": 2}, results, NOW, set())
        self.assertEqual([i["title"] for i in chosen], ["The Wire - Nov 27"])
        self.assertEqual(chosen[0]["video_link_id"], "abc123DEF45")
        self.assertEqual(chosen[0]["audio_link"], "https://pod/w27.mp3")
        self.assertEqual(chosen[0]["notes"], "//The Wire//")
        html = build.render_item(chosen[0], NOW, dt.timedelta(minutes=30))
        self.assertIn('data-audio="https://pod/w27.mp3"', html)


class SettingsFiles(unittest.TestCase):
    """The settings files must read; a typo in one would stop every rebuild."""

    def test_feeds_toml(self):
        import tomllib
        config = tomllib.loads(build.CONFIG.read_text(encoding="utf-8"))
        self.assertTrue(config["site_name"])
        for section in config["section"]:
            self.assertIn(section.get("column", 1), (1, 2, 3), section["title"])
            for feed in section.get("feeds", []):
                self.assertTrue(feed["url"].startswith("https://"), feed["name"])
        self.assertTrue(any(s.get("collect_pop_culture") for s in config["section"]))

    def test_topics_and_prompts(self):
        import tomllib
        build.load_topics()
        prompts = tomllib.loads(build.PROMPTS.read_text(encoding="utf-8"))
        for task in ("summary", "reading"):
            self.assertTrue(prompts["task"][task]["system"] and prompts["task"][task]["instruction"])


class Readings(unittest.TestCase):
    config = {"readings": {"feed": "x", "link": "https://bible.usccb.org/daily-bible-reading"}}

    def test_todays_entry_by_eastern_date(self):
        # 03:00 UTC on 28 Nov is still 27 Nov in the eastern US, the USCCB's day.
        now = dt.datetime(2026, 11, 28, 3, 0, tzinfo=UTC)
        items = [
            {"title": "Saturday of the Thirty-fourth Week in Ordinary Time", "link": "https://bible.usccb.org/bible/readings/112826.cfm",
             "when": dt.datetime(2026, 11, 28, 10, 0, tzinfo=UTC)},
            {"title": "Friday of the Thirty-fourth Week in Ordinary Time", "link": "https://bible.usccb.org/bible/readings/112726.cfm",
             "when": dt.datetime(2026, 11, 27, 10, 0, tzinfo=UTC)},
        ]
        self.assertEqual(build.todays_readings(self.config, now, items),
                         ("Friday of the Thirty-fourth Week in Ordinary Time", "https://bible.usccb.org/bible/readings/112726.cfm"))

    def test_no_entry_for_today_falls_back_to_the_general_page(self):
        self.assertEqual(build.todays_readings(self.config, NOW, []), ("", "https://bible.usccb.org/daily-bible-reading"))


class ClaudeMaterial(unittest.TestCase):
    def test_summaries_are_short_plain_text(self):
        self.assertEqual(build._short("<ol><li>CBS News</li><li>U.S. strikes vessel</li></ol>"),
                         "CBS News U.S. strikes vessel")
        long = "word " * 100
        cut = build._short(long, limit=30)
        self.assertTrue(cut.endswith("…") and len(cut) <= 31 and not cut[:-1].endswith(" "))

    def test_digest_has_sections_links_and_figures(self):
        story = item("Senate passes defense bill", "https://news/a", 2)
        story["summary"] = "The bill funds the Navy."
        ind = {"name": "Unemployment rate", "format": "percent", "decimals": 1, "frequency": "monthly", "note": "n"}
        rows = [(dt.date(2026, 9, 1), 4.2), (dt.date(2026, 10, 1), 4.1)]
        text = build.digest_text([], [({"title": "Top News"}, [story]), ({"title": "Empty"}, [])],
                                 [{"ind": ind, "rows": rows, "error": None}], NOW)
        self.assertIn("gathered 2026-11-27 18:00 UTC", text)
        self.assertIn("## Top News\n- Senate passes defense bill (Src, 2h ago) https://news/a\n  The bill funds the Navy.", text)
        self.assertNotIn("## Empty", text)
        self.assertIn("Unemployment rate: 4.1% (Oct 2026); previous 4.2% (Sep 2026)", text)


class EconomyTiles(unittest.TestCase):
    def test_economy_band_left_off_when_no_figures_load(self):
        ind = {"name": "Unemployment rate", "series": "UNRATE", "format": "percent"}
        dead = [{"ind": ind, "rows": [], "error": "needs the FRED_API_KEY secret on GitHub"}]
        html = build.render_page({"site_name": "T"}, [], [], [], 0, NOW, dead)
        self.assertNotIn('id="economy"', html)
        self.assertNotIn('href="#economy"', html)

    def test_fred_json_skips_blank_days(self):
        data = b'{"observations": [{"date": "2026-11-25", "value": "0.24"}, {"date": "2026-11-26", "value": "."}, {"date": "2026-11-27", "value": "-0.05"}]}'
        self.assertEqual(build.parse_fred_json(data),
                         [(build.dt.date(2026, 11, 25), 0.24), (build.dt.date(2026, 11, 27), -0.05)])

    def test_fred_csv_skips_blank_days(self):
        rows = build.parse_fred_csv(b"observation_date,T10Y2Y\n2026-11-25,0.24\n2026-11-26,\n2026-11-27,-0.05\n")
        self.assertEqual(rows, [(dt.date(2026, 11, 25), 0.24), (dt.date(2026, 11, 27), -0.05)])

    def test_year_over_year(self):
        rows = [(dt.date(2025, 10, 1), 200.0), (dt.date(2026, 9, 1), 205.0), (dt.date(2026, 10, 1), 206.0)]
        [(when, change)] = build.year_over_year(rows)
        self.assertEqual(when, dt.date(2026, 10, 1))
        self.assertAlmostEqual(change, 3.0)

    def test_formats(self):
        self.assertEqual(build.format_value(4.1, {"format": "percent", "decimals": 1}), "4.1%")
        self.assertEqual(build.format_value(-0.07, {"format": "points", "decimals": 2}), "−0.07")
        self.assertEqual(build.format_value(0.25, {"format": "points", "decimals": 2}), "+0.25")
        self.assertEqual(build.format_value(189000, {"format": "thousands", "decimals": 0}), "189K")

    def test_tile_says_better_or_worse(self):
        ind = {"name": "Unemployment rate", "format": "percent", "decimals": 1, "up_is": "bad",
               "frequency": "monthly", "note": "n"}
        rows = [(dt.date(2026, m, 1), v) for m, v in [(8, 4.1), (9, 4.2), (10, 4.1)]]
        html = build.render_tile({"ind": ind, "rows": rows, "error": None})
        self.assertIn("4.1%", html)
        self.assertIn('class="tile-delta good"', html)
        self.assertIn("▼ 0.1 pts since Sep · better", html)

    def test_unchanged_and_unavailable_tiles(self):
        ind = {"name": "Fed funds rate", "format": "percent", "decimals": 2, "frequency": "daily"}
        rows = [(dt.date(2026, 11, 25), 3.88), (dt.date(2026, 11, 26), 3.88)]
        self.assertIn("unchanged on the day", build.render_tile({"ind": ind, "rows": rows, "error": None}))
        self.assertIn("Not available this time (HTTP 500)",
                      build.render_tile({"ind": ind, "rows": [], "error": "HTTP 500"}))


if __name__ == "__main__":
    unittest.main()
