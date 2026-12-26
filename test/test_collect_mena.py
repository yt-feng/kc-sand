"""Offline tests only. Feed requests are stubbed in every collection test."""

import gzip
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime
from unittest.mock import patch

from scripts import collect_mena as rss

NOW = datetime(2026, 12, 26, 0, tzinfo=UTC)
FEED = {"id": "daily", "url": "https://www.example.org/feed/", "language": "en"}


def xml(*entries):
    return (
        '<rss xmlns:media="http://search.yahoo.com/mrss/" '
        'xmlns:content="http://purl.org/rss/1.0/modules/content/">'
        "<channel>" + "".join(entries) + "</channel></rss>"
    ).encode()


def item(link, date="Fri, 25 Dec 2026 23:00:00 GMT", extra=""):
    return (f"<item><title>Oil &amp; trade</title><link>{link}</link>"
            f"<pubDate>{date}</pubDate>{extra}</item>")


class ParseTests(unittest.TestCase):
    def test_publishers_with_named_timezone_suffixes(self):
        for zone, hour in (("EET", "19"), ("EEST", "18"), ("Z", "21")):
            with self.subTest(zone=zone):
                body = xml(item("/story", f"Fri, 25 Dec 2026 21:29:36 {zone}"))
                row, = rss.parse_feed(FEED, body, NOW)
                self.assertEqual(row["publishedAt"], f"2026-12-25T{hour}:29:36Z")
        self.assertIsNone(rss.timestamp("Fri, 25 Dec 2026 21:29:36 XYZ"))

    def test_newest_first_tracking_dedup_date_boundaries_and_limit(self):
        body = xml(
            item("/too-old", "2026-12-24T11:59:59Z"),
            item("/future", "2026-12-26T00:00:01Z"),
            item("/at-limit", "2026-12-24T12:00:00Z"),
            item("/story?ref=1&amp;utm_source=feed#photo"),
            item("/story?gclid=ignored&amp;ref=1", "Sat, 26 Dec 2026 04:00:00 +0400"),
            item("/unknown", "not a date"),
            item("/no-zone", "2026-12-25T23:58:00"),
        )
        rows = rss.parse_feed(FEED, body, NOW)
        self.assertEqual([row["url"] for row in rows],
                         ["https://www.example.org/story?ref=1", "https://www.example.org/at-limit"])
        self.assertEqual(rows[0]["publishedAt"], "2026-12-26T00:00:00Z")
        self.assertEqual(len(rss.parse_feed(FEED, xml(*(item(f"/{i}") for i in range(22))), NOW)), 15)
        self.assertEqual(rss.parse_feed(FEED, xml(item("/old", "2026-01-01T00:00:00Z")), NOW), [])

    def test_rss_content_cleanup_and_image_priority(self):
        body = xml(item("https://example.org/news", extra="""
            <description><![CDATA[<script>run()</script><p>First&nbsp;line</p><style>hide</style>]]></description>
            <content:encoded><![CDATA[<img src="https://cdn.example.org/photo.jpg"/>Full text]]></content:encoded>
            <media:thumbnail url="https://cdn.example.org/small.jpg" width="200"/>
            <media:content medium="image" url="https://cdn.example.org/photo?width=1280&amp;height=720" width="1280" height="720"/>
            <enclosure type="audio/mpeg" url="https://example.org/podcast.mp3"/>
        """))
        row, = rss.parse_feed(FEED, body, NOW)
        self.assertEqual(row, {
            "feedId": "daily", "url": "https://example.org/news", "title": "Oil & trade",
            "publishedAt": "2026-12-25T23:00:00Z", "summary": "First line",
            "imageUrl": "https://cdn.example.org/photo?width=1280&height=720",
            "imageWidth": 1280, "imageHeight": 720,
        })

    def test_atom_alternate_link_date_priority_and_escaped_html(self):
        body = """<feed xmlns="http://www.w3.org/2005/Atom">
            <entry><title>أخبار الاقتصاد</title>
            <link rel="self" href="https://example.org/id"/>
            <link rel="alternate" href="https://example.org/report"/>
            <published>2026-12-25T22:30:00+03:00</published><updated>2026-12-25T23:00:00Z</updated>
            <summary type="html">&lt;p&gt;تحليل&lt;/p&gt;&lt;img src="/main.jpg" width="600"/&gt;</summary>
            </entry></feed>""".encode()
        row, = rss.parse_feed(FEED, body, NOW)
        self.assertEqual(row["publishedAt"], "2026-12-25T19:30:00Z")
        self.assertEqual(row["url"], "https://example.org/report")
        self.assertEqual(row["summary"], "تحليل")
        self.assertEqual((row["imageUrl"], row["imageWidth"]), ("https://example.org/main.jpg", 600))

    def test_unsupported_urls_bad_xml_and_unsafe_images(self):
        links = ["http://example.org/a", "https://example.org.evil.org/b", "https://user@example.org/c",
                 "https://example.org:9000/d", "javascript:bad()", "//example.com/path"]
        body = xml(*(item(link) for link in links), item("/good", extra="""
            <enclosure type="image/jpeg" url="http://example.org/bad.jpg"/>
            <description><![CDATA[<img src="https://track.example.org/i.png" width="1">]]></description>
            <image>https://127.0.0.1/img</image>"""))
        row, = rss.parse_feed(FEED, body, NOW)
        self.assertEqual(row["imageUrl"], "")
        for body in (b"<html/>", b"<!DOCTYPE rss><rss/>", xml(), b"x" * 100):
            with self.subTest(body=body), patch.object(rss, "MAX_XML", 90), self.assertRaises(ValueError):
                rss.parse_feed(FEED, body, NOW)
        with self.assertRaises(ValueError):
            rss.PublisherRedirect().redirect_request(rss.Request(FEED["url"]), None, 302, "", {}, "https://evil.org/")

    def test_short_excerpt_and_atom_namespace_updated(self):
        body = ("""<rss xmlns:a10="http://www.w3.org/2005/Atom"><channel><item>
            <guid>https://example.org/example</guid><title>""" + "🔎" * 220 +
                """</title><a10:updated>2026-12-25T07:52:00Z</a10:updated>
            <description>""" + "界" * 1400 + """</description></item></channel></rss>""").encode()
        row, = rss.parse_feed(FEED, body, NOW)
        self.assertEqual(len(row["summary"]), 400)
        self.assertTrue(row["summary"].endswith("…"))
        self.assertLessEqual(len(row["title"].encode("utf-16-le")), 600)


class CollectionTests(unittest.TestCase):
    @staticmethod
    def mock_download(url):
        if url.endswith("/bad"):
            raise TimeoutError("do not print this request URL")
        return xml(item("/shared"), *(item(f"{url}/story-{i}", extra='<enclosure type="image/png" url="https://images.example.org/card.png"/>')
                                      for i in range(5)))

    def test_partial_failure_global_counts_and_output_budget(self):
        feeds = [dict(FEED, id=str(i), url=FEED["url"] + str(i)) for i in range(5)]
        feeds.append(dict(FEED, id="bad", url=FEED["url"] + "bad"))
        with (patch.object(rss, "download", self.mock_download), redirect_stdout(io.StringIO()),
              redirect_stderr(io.StringIO()) as errors):
            raw = rss.collect(feeds, NOW)
            payload = json.loads(raw)
            self.assertEqual(payload["schema"], "kc-sand-mena/v1")
            self.assertEqual(payload["generatedAt"], "2026-12-26T00:00:00Z")
            self.assertEqual(len(payload["items"]), 26)
            self.assertEqual(len({i["url"] for i in payload["items"]}), 26)
            self.assertEqual(payload["feeds"][-1], {"id": "bad", "status": "error", "count": 0})
            self.assertNotIn("do not print", errors.getvalue())
            with patch.object(rss, "MAX_OUTPUT", len(raw) - 1):
                compact = rss.collect(feeds, NOW)
                self.assertLess(len(compact), len(raw))
                data = json.loads(compact)
                self.assertEqual(sum(f["count"] for f in data["feeds"]), len(data["items"]))
            with self.assertRaisesRegex(ValueError, "insufficient coverage"):
                rss.collect(feeds[:3], NOW)

    def test_response_limit_without_content_length(self):
        response = io.BytesIO(b"123456")
        response.status, response.headers = 200, {}
        with (patch.object(rss, "build_opener") as opener, patch.object(rss, "MAX_XML", 5),
              self.assertRaisesRegex(ValueError, "oversized")):
            opener.return_value.open.return_value = response
            rss.download(FEED["url"])

    def test_gzip_with_or_without_header_and_inflated_size_limit(self):
        body = xml(item("/story", extra="<description>" + "文" * 400 + "</description>"))
        wire = gzip.compress(body)
        for headers in ({"Content-Encoding": "GZip"}, {}):
            with self.subTest(headers=headers):
                response = io.BytesIO(wire)
                response.status = 200
                response.headers = {**headers, "Content-Length": f"{len(wire)}, {len(wire)}"}
                self.assertEqual(rss.read_body(response, float("inf")), body)
                response.seek(0)
                with (patch.object(rss, "MAX_XML", len(body) - 1),
                      self.assertRaisesRegex(ValueError, "oversized inflated")):
                    rss.read_body(response, float("inf"))

    def test_ambiguous_content_length(self):
        response = io.BytesIO(b"12345")
        response.status, response.headers = 200, {"Content-Length": "5, 9"}
        with self.assertRaisesRegex(ValueError, "invalid content length"):
            rss.read_body(response, float("inf"))


if __name__ == "__main__":
    unittest.main()
