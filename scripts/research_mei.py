"""English research from the Middle East Institute in Washington."""

from datetime import datetime
from http.client import HTTPException
import re
from itertools import islice
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree as ET

from bs4 import BeautifulSoup


HOSTS = {"mei.edu", "www.mei.edu"}
BASE = "https://mei.edu/"
LISTS = ("research-commentary/", "research-commentary-publications/", "reports/")
ROUTES = ("publication", "report", "policymemo", "brief", "commentary")
ARTICLE = re.compile(r"/(" + "|".join(ROUTES) + r")/[^/?#\s]+/?$")
MONTH_DATE = re.compile(r"\b[A-Z][a-z]+ \d{1,2}, \d{4}\b")
STOP = {"more like this", "related publications", "get updates from the middle east institute"}
DOWNLOAD = re.compile(r"^(?:read|download|view|open)\b.*\bpdf\b|^pdf$", re.I)
EXTERNAL = re.compile(r"^read (?:more|the full (?:article|text|piece)) (?:in|on|at)\b", re.I)
FETCH_ERRORS = (OSError, HTTPException, ValueError, RuntimeError, ET.ParseError)


def _date(value):
    try:
        return datetime.strptime(value, "%B %d, %Y").date().isoformat()
    except ValueError:
        return ""


def _record(records, href, day):
    try:
        link = urlsplit(urljoin(BASE, href))
    except ValueError:
        return
    if link.scheme == "https" and link.netloc in HOSTS and ARTICLE.fullmatch(link.path):
        url = BASE.rstrip("/") + link.path.rstrip("/") + "/"
        records[url] = records.get(url) or day


def _listing(records, content):
    soup = BeautifulSoup(content, "html.parser")
    for a in soup.select("a[href]"):
        href = a["href"]
        if not any(route + "/" in href for route in ROUTES):
            continue
        # The image and headline links in each card usually point to the same page.
        day = ""
        for parent in a.parents:
            if parent.name in {"body", "main", "html", "[document]"}:
                break
            dates = MONTH_DATE.findall(parent.get_text(" ", strip=True))
            if dates:
                if len(dates) == 1:
                    day = _date(dates[0])
                break
        _record(records, href, day)


def _xml(fetch, path):
    content = fetch(BASE + path)
    if b"<!DOCTYPE" in content.upper():
        raise ValueError("not a publisher sitemap")
    return ET.fromstring(content)


def _sitemap(records, fetch, missing):
    root = _xml(fetch, "sitemap_index.xml")
    maps = {}
    for loc in root.findall("./{*}sitemap/{*}loc"):
        m = re.fullmatch(r"https://(?:www\.)?mei\.edu/([a-z]+)-sitemap(\d*)\.xml", loc.text or "")
        # MEI combines these permalink families under its "research" post type.
        if m and (m[1] == "research" or m[1] in missing):
            maps.setdefault(m[1], []).append((int(m[2] or 1), m[0].split("/")[-1]))
    for pages in maps.values():
        try:
            page = _xml(fetch, max(pages)[1])
        except FETCH_ERRORS:
            continue
        for item in page.findall("./{*}url"):
            # lastmod is only a discovery hint. parse() verifies the publication date.
            href = item.findtext("{*}loc") or ""
            if any("/" + route + "/" in href for route in missing):
                _record(records, href, (item.findtext("{*}lastmod") or "")[:10])


def discover(fetch, since=None):
    records = {}
    error = None
    for path in LISTS:
        try:
            _listing(records, fetch(BASE + path))
        except FETCH_ERRORS as exc:
            error = exc
    missing = set(ROUTES) - {urlsplit(url).path.split("/")[1] for url in records}
    if missing:
        try:
            _sitemap(records, fetch, missing)
        except FETCH_ERRORS as exc:
            error = exc
    if not records:
        if error is not None:
            raise error
        raise ValueError("MEI research index empty")
    ordered = sorted(records, key=records.get, reverse=True)
    keep = {next((u for u in ordered if u.startswith(BASE + route + "/")), None)
            for route in ("report", "publication")}
    return [u for i, u in enumerate(ordered)
            if u in keep or i < 40 and (not since or not records[u] or records[u] >= since)]


def _published(soup, header):
    meta = soup.select_one('meta[property="article:published_time"][content]')
    if meta and meta["content"]:
        return meta["content"][:10]
    for ld in soup.select('script[type="application/ld+json"]'):
        match = re.search(r'"datePublished"\s*:\s*"(\d{4}-\d{2}-\d{2})', ld.get_text())
        if match:
            return match[1]
    published = MONTH_DATE.search(header)
    return _date(published[0]) if published else ""


def _header(title):
    # Exclude dates inside the title, body and related stories.
    for s in title.next_elements:
        if not isinstance(s, str) or not s.strip() or title in s.parents:
            continue
        line = " ".join(s.split())
        if line.lower() in STOP or len(line) > 180:
            break
        yield line


def parse(url, soup):
    """MEI combines native long reads with explicitly credited external excerpts."""
    path = urlsplit(url).path
    title = soup.select_one(".research-hero h1") or soup.find("h1")
    if not title or not ARTICLE.fullmatch(path):
        raise ValueError("MEI article heading missing")
    authors, paragraphs, pdfs = [], [], []
    header = " ".join(islice(_header(title), 12))
    external = "external publication" in header.lower()
    external_url = ""
    date = _published(soup, header)
    for node in title.find_all_next(["h2", "h3", "h4", "h5", "p", "li", "tr", "a", "time", "span", "footer"]):
        if node.name == "footer":
            break
        if node.find_parent(["menu", "nav", "form", "aside", "script", "style", "figcaption"]):
            continue
        line = " ".join(node.get_text(" ", strip=True).split())
        if line.lower() in STOP or line.startswith("The Middle East Institute (MEI) is an independent"):
            break
        if line.lower() == "back to top" or (not line and node.name not in ("a", "time")):
            continue
        if line.lower() == "external publication" or EXTERNAL.match(line):
            external = True
            if node.name != "a":
                continue
        if not date and node.name == "time" and not paragraphs:
            date = node.get("datetime", "")[:10]
        if MONTH_DATE.fullmatch(line):
            if not date and not paragraphs:
                date = _date(line)
            continue
        if node.name == "a":
            try:
                target = urlsplit(urljoin(url, node.get("href", "")))
            except ValueError:
                continue
            if target.scheme != "https":
                continue
            if target.netloc not in HOSTS:
                # A "Read More in …" button credits the original publisher.
                # Save only a direct link. Never request an external website.
                if (EXTERNAL.match(line) and not external_url
                        and re.fullmatch(r"[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", target.netloc)
                        and not re.search(r"[\x00-\x20\\]", target.path)):
                    external_url = target._replace(query="", fragment="").geturl()
                continue
            if target.path.startswith("/person/") and line and not paragraphs and line not in authors:
                authors.append(line)
            elif (target.path.lower().endswith(".pdf") and target.path.startswith("/wp-content/uploads/")
                  and (DOWNLOAD.match(line or node.get("aria-label", "")) or node.has_attr("download"))):
                href = target._replace(fragment="").geturl()
                if href not in pdfs:
                    pdfs.append(href)
            continue
        if node.name in ("span", "time") or node.find_parent(["li", "tr"]):
            continue
        if (DOWNLOAD.match(line) or line.startswith(("Photo by ", "Photo illustration by "))
                or node.select_one('a[href*="/person/"], a[href*="/topics/"], a[href*="/regions/"]')
                and not paragraphs):
            continue
        paragraphs.append(line)
    return {"title": title.get_text(" ", strip=True), "date": date,
            "authors": authors, "kind": "report" if path.startswith(("/report/", "/policymemo/")) else "analysis",
            "text": "\n\n".join(paragraphs), "pdfs": pdfs, "external": external,
            "external_url": external_url}
