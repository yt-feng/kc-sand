"""Build a bounded GateX intake snapshot from the configured publisher feeds."""

import argparse
import gzip
import io
import json
import re
import sys
import time
import xml.etree.ElementTree as ET
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import unquote_plus, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


CONFIG = Path(__file__).resolve().parents[1] / "config" / "mena-feeds.json"
MAX_XML = 3 * 1024 * 1024
MAX_OUTPUT = 2_000_000
MAX_AGE = timedelta(hours=36)
TRACKING = re.compile(r"^(utm_|mc_(?:cid|eid)$|fbclid$|gclid$|msclkid$|igshid$)", re.I)
IMAGE_FILE = re.compile(r"\.(?:jpe?g|webp|avif|png|gif)(?:[?#]|$)", re.I)
ZONE_OFFSETS = {"EET": "+0200", "EEST": "+0300", "Z": "+0000"}


class FeedError(ValueError):
    """Fixed diagnostics only. Never include a URL or publisher response."""


def iso(value):
    return value.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def timestamp(value):
    # Wamda uses Eastern European time and Hürriyet uses a standalone Z.
    value = re.sub(r"\s+(EET|EEST|Z)$", lambda m: " " + ZONE_OFFSETS[m[1].upper()], value, flags=re.I)
    for parse in (datetime.fromisoformat, parsedate_to_datetime):
        try:
            dt = parse(value)
            if dt.tzinfo:
                return dt.astimezone(UTC)
        except (ValueError, TypeError, OverflowError):
            pass
    return None


def safe_link(raw, base="", *, image=False):
    """Articles stay on the publisher host. Image URLs are metadata only."""
    raw = raw.strip()
    if not raw or len(raw) > 1800 or re.search(r"[\x00-\x20\\]", raw):
        return ""
    try:
        u = urlsplit(urljoin(base, raw))
        host = u.hostname or ""
        if (u.scheme != "https" or u.username is not None or u.port is not None
                or not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", host)
                or host.endswith((".local", ".internal", ".localhost"))):
            return ""
        if base and not image and host.removeprefix("www.") != urlsplit(base).hostname.removeprefix("www."):
            return ""
        query = u.query
        if not image:
            query = "&".join(part for part in query.split("&")
                             if not TRACKING.match(unquote_plus(part.partition("=")[0])))
        clean = u._replace(netloc=host, query=query, fragment="").geturl()
        return clean if len(clean) <= 1800 else ""
    except ValueError:
        return ""


class PublisherRedirect(HTTPRedirectHandler):
    max_redirections = 3

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not safe_link(newurl, req.full_url):
            raise FeedError("unexpected redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def read_body(response, deadline):
    # Bound the wire bytes and the inflated XML separately. Some upstream
    # servers compress even when the client only advertises identity.
    if response.status != 200:
        raise FeedError("unexpected HTTP status")
    lengths = {s.strip() for s in response.headers.get("Content-Length", "").split(",")}
    if lengths != {""}:
        length = next(iter(lengths))
        if len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,15}", length):
            raise FeedError("invalid content length")
        if int(length) > MAX_XML:
            raise FeedError("oversized response")
    body = bytearray()
    while len(body) <= MAX_XML:
        if time.monotonic() >= deadline:
            raise TimeoutError
        chunk = response.read1(min(65536, MAX_XML + 1 - len(body)))
        if not chunk:
            break
        body.extend(chunk)
    if len(body) > MAX_XML:
        raise FeedError("oversized response")
    encoding = response.headers.get("Content-Encoding", "identity").lower().strip()
    if encoding in ("gzip", "x-gzip") or body.startswith(b"\x1f\x8b"):
        with gzip.GzipFile(fileobj=io.BytesIO(body), mode="rb") as compressed:
            body = compressed.read(MAX_XML + 1)
        if len(body) > MAX_XML:
            raise FeedError("oversized inflated feed")
    elif encoding not in ("", "identity"):
        raise FeedError("unsupported content encoding")
    return bytes(body)


def download(url):
    request = Request(url, headers={
        "User-Agent": "GateX-Newsfeed/1.0",
        "Accept-Encoding": "gzip, identity",
        "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, */*;q=0.1",
    })
    opener = build_opener(PublisherRedirect())
    for attempt in range(2):
        try:
            deadline = time.monotonic() + 20
            with opener.open(request, timeout=10) as response:
                return read_body(response, deadline)
        except HTTPError as exc:
            exc.close()
            if attempt or exc.code not in (408, 500, 502, 503, 504):
                raise
        except (OSError, HTTPException):
            if attempt:
                raise
        time.sleep(1)


def tag(node):
    return node.tag.rsplit("}", 1)[-1].lower()


def first(node, *names):
    return next((child for name in names for child in node if tag(child) == name), None)


def field(node, *names):
    child = first(node, *names)
    return "".join(child.itertext()).strip() if child is not None else ""


def dimension(value):
    match = re.fullmatch(r"(\d{1,5})(?:px)?", value or "")
    return min(int(match[1]), 20000) if match else 0


class Fragment(HTMLParser):
    """Extract visible text and image attributes without loading a web page."""

    def __init__(self):
        super().__init__()
        self.parts = []
        self.images = []
        self.hidden = 0

    def handle_starttag(self, name, attrs):
        if name in ("style", "script", "noscript", "template"):
            self.hidden += 1
        if name == "img" and not self.hidden:
            a = dict(attrs)
            self.images.append((a.get("data-src") or a.get("src") or "", a, 1))

    def handle_endtag(self, name):
        if name in ("style", "script", "noscript", "template"):
            self.hidden = max(0, self.hidden - 1)

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)

    def extract(self, text, limit):
        self.feed(text)
        self.close()
        clean = " ".join(" ".join(self.parts).split())
        # Match the Worker's JavaScript string-length limits for emoji too.
        prefix = clean[:limit + 1].encode("utf-16-le")
        if len(prefix) <= 2 * limit:
            return clean
        return prefix[:2 * (limit - 1)].decode("utf-16-le", "ignore").rstrip() + "…"


def story_metadata(entry, url):
    summary = ""
    images = []
    for key in ("description", "summary", "encoded", "content"):
        node = first(entry, key)
        if node is None or node.get("url"):
            continue
        fragment = Fragment()
        text = fragment.extract(" ".join(node.itertext()), 400)
        summary = summary or text
        images.extend(fragment.images)
    for node in entry.iter():
        name, attrs = tag(node), node.attrib
        raw = attrs.get("url") or attrs.get("href") or attrs.get("src") or ""
        if name in ("image", "featured_image", "imageurl"):
            raw = raw or field(node, "url") or node.text or ""
        elif name in ("enclosure", "content") or (name == "link" and node.get("rel") == "enclosure"):
            if not (node.get("medium") == "image" or node.get("type", "").startswith("image/") or IMAGE_FILE.search(raw)):
                continue
        elif name not in ("thumbnail", "img"):
            continue
        images.append((raw, attrs, 0 if name == "thumbnail" else 2))
    best, score = ("", 0, 0), (-1, -1)
    for raw, attrs, preference in images:
        image = safe_link(raw, url, image=True)
        w, h = dimension(attrs.get("width")), dimension(attrs.get("height"))
        if not image or 0 < w < 100 or 0 < h < 60 or re.search(r"gravatar|tracking.pixel|stats\.wp\.com|/emoji/", image, re.I):
            continue
        rank = (preference, w)
        if rank > score:
            best, score = (image, w, h), rank
    return summary, *best


def parse_feed(feed, body, now):
    if len(body) > MAX_XML:
        raise FeedError("oversized feed")
    xml = body.decode("utf-8-sig").strip()
    if "\0" in xml or "<!DOCTYPE" in xml or "<!ENTITY" in xml:
        raise FeedError("unsupported XML")
    root = ET.fromstring(xml)
    if tag(root) == "rss" and first(root, "channel") is not None:
        entries = [e for e in first(root, "channel") if tag(e) == "item"]
    elif tag(root) == "feed":
        entries = [e for e in root if tag(e) == "entry"]
    else:
        raise FeedError("expected RSS or Atom")
    candidates = []
    recognized = False
    for entry in entries:
        link = next((e for e in entry if tag(e) == "link" and e.get("rel", "alternate") == "alternate"), None)
        raw = (link.get("href") or link.text or "") if link is not None else ""
        if not raw.strip():
            guid = first(entry, "guid")
            if guid is None or guid.get("isPermaLink", "true").lower() == "false":
                continue
            raw = safe_link(guid.text or "")
        url = safe_link(raw, feed["url"])
        date = timestamp(field(entry, "pubdate", "published", "date", "updated"))
        title = Fragment().extract(field(entry, "title"), 300)
        if not title or not url or not date or date > now:
            continue
        recognized = True
        if now - date <= MAX_AGE:
            candidates.append((date, title, url, entry))
    if not recognized:
        raise FeedError("no dated publisher items")
    items = []
    seen = set()
    for date, title, url, entry in sorted(candidates, key=lambda candidate: candidate[0], reverse=True):
        if url in seen:
            continue
        summary, image, width, height = story_metadata(entry, url)
        items.append(dict(feedId=feed["id"], title=title, url=url, publishedAt=iso(date),
                          summary=summary, imageUrl=image, imageWidth=width, imageHeight=height))
        seen.add(url)
        if len(items) == 15:
            break
    return items


def encode(payload):
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()


def collect(feeds, now):
    if (not feeds or len({f["id"] for f in feeds}) != len(feeds)
            or any(not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", f["id"]) or not safe_link(f["url"]) for f in feeds)):
        raise ValueError("invalid feed configuration")

    def fetch(feed):
        try:
            return parse_feed(feed, download(feed["url"]), now)
        except Exception as exc:
            # A single malformed publisher must not stop the other feeds.
            reason = str(exc) if isinstance(exc, FeedError) else type(exc).__name__
            if isinstance(exc, HTTPError):
                reason = f"HTTP {exc.code}"
            print(f'{feed["id"]}: {reason}', file=sys.stderr)
            return None

    statuses, candidates = [], []
    with ThreadPoolExecutor(max_workers=6) as pool:
        for feed, result in zip(feeds, pool.map(fetch, feeds)):
            statuses.append(dict(id=feed["id"], status="ok" if result is not None else "error", count=0))
            candidates.extend(result or [])
    payload = dict(schema="kc-sand-mena/v1", generatedAt=iso(now), feeds=statuses, items=[])
    # Reserve the extra decimal place for final feed counts and the array commas.
    remaining = MAX_OUTPUT - len(encode(payload)) - len(feeds)
    seen, counts = set(), Counter()
    for item in sorted(candidates, key=lambda row: row["publishedAt"], reverse=True):
        if item["url"] in seen:
            continue
        size = len(encode(item)) + 1
        if size > remaining:
            continue
        payload["items"].append(item)
        seen.add(item["url"])
        counts[item["feedId"]] += 1
        remaining -= size
    for status in statuses:
        status["count"] = counts[status["id"]]
    ok = sum(s["status"] == "ok" for s in statuses)
    english = sum(f["language"] == "en" and counts[f["id"]] > 0 for f in feeds)
    print(f"Feeds {ok}/{len(feeds)}, recent English feeds {english}, distinct stories {len(seen)}")
    if ok * 3 < len(feeds) or len(seen) < 20 or english < 5:
        raise ValueError("insufficient coverage, refusing to publish")
    return encode(payload)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = collect(json.loads(CONFIG.read_text(encoding="utf-8")), datetime.now(UTC))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(result)


if __name__ == "__main__":
    main()
