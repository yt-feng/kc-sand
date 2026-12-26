"""Arab Gulf States Institute. Publications and analyses share /analysis/ URLs."""

import re
from datetime import datetime
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree as ET

from bs4 import BeautifulSoup


HOSTS = {"agsi.org", "www.agsi.org"}
ROOT = "https://agsi.org"
ARTICLE = re.compile(r"https://agsi\.org/analysis/[^/?#]+/?")
SITEMAP = re.compile(r"https://agsi\.org/analysis-sitemap(\d*)\.xml")
DOWNLOAD = re.compile(r"\b(?:download|(?:read|view|get) (?:the )?(?:full|entire)|full (?:paper|report)|pdf)\b", re.I)


def _date(tag):
    if tag:
        for fmt in ("%b %d, %Y", "%B %d, %Y"):
            try:
                return datetime.strptime(tag.get_text(strip=True), fmt).date().isoformat()
            except ValueError:
                continue
    return ""


def _cards(page):
    listing = BeautifulSoup(page, "html.parser")
    results = {}
    for card in listing.select(".post-card__text-inner"):
        anchor = card.select_one(".post-card__title a[href]")
        url = urljoin(ROOT, anchor["href"]) if anchor else ""
        if ARTICLE.fullmatch(url):
            results[url] = _date(card.select_one(".post-info__item--date"))
    return results


def discover(fetch, since=None):
    """Use the newest numbered Yoast shard. Article dates are checked separately."""
    candidates = {}
    try:
        index = ET.fromstring(fetch(ROOT + "/sitemap_index.xml"))
        shards = {}
        for loc in index.findall("{*}sitemap/{*}loc"):
            match = SITEMAP.fullmatch(loc.text or "")
            if match:
                shards[int(match[1] or 1)] = loc.text
        # A new shard initially holds only a few posts.
        for number in sorted(shards, reverse=True)[:2]:
            page = ET.fromstring(fetch(shards[number]))
            for item in page.findall("{*}url"):
                url = item.findtext("{*}loc", "")
                if ARTICLE.fullmatch(url):
                    candidates[url] = item.findtext("{*}lastmod", "")
            if len(candidates) >= 20:
                break
    except Exception:
        # The public listing works even if the publisher's sitemap is offline.
        pass
    if not candidates:
        candidates = _cards(fetch(ROOT + "/analysis/"))
    if not candidates:
        raise ValueError("AGSI analysis index empty")
    keep = {max(candidates, key=candidates.get)}
    try:
        # Reports use the same permalinks but can be several months apart.
        papers = _cards(fetch(ROOT + "/media-type/publications/"))
        if papers:
            keep.add(max(papers, key=papers.get))
            for url, published in papers.items():
                candidates.setdefault(url, published)
    except Exception:
        # The /analysis/ sitemap also includes new publications.
        pass
    ordered = sorted(candidates, key=candidates.get, reverse=True)
    if not since:
        return [url for i, url in enumerate(ordered) if i < 20 or url in keep]
    return [url for url in ordered if url in keep or not candidates[url]
            or candidates[url][:10] >= since]


def parse(url, soup):
    hero = soup.select_one(".analysis-hero")
    body = soup.select_one(".analysis-content__content")
    if not hero or not hero.h1 or not body:
        raise ValueError("missing AGSI article")
    authors = [a.get_text(" ", strip=True) for a in hero.select(".author__name")]
    report = bool(hero.select_one('.post-info .publications, a[href$="/media-type/publications/"]'))
    pdfs = []
    # Some articles cite dozens of PDFs. Only retain a marked original download.
    for link in soup.select(".analysis-hero a[href], .analysis-content a[href]"):
        label = link.get_text(" ", strip=True) or link.get("aria-label", "")
        if not (link.has_attr("download") or DOWNLOAD.search(label)):
            continue
        try:
            target = urlsplit(urljoin(url, link["href"]))
        except ValueError:
            continue
        if (target.scheme == "https" and target.netloc in HOSTS
                and target.path.lower().endswith(".pdf")
                and target.path.startswith("/wp-content/uploads/")):
            pdfs.append(target._replace(fragment="").geturl())
            link.decompose()

    for tag in body.select(".analysis-content__disclaimer, script, style, noscript, form"):
        tag.decompose()
    # Block boundaries preserve nested Iran Media Review lists without duplication.
    for tag in body.select("p, li, h1, h2, h3, h4, h5, h6, br, blockquote, tr, figcaption"):
        tag.insert_before("\n")
        tag.insert_after("\n")
    for cell in body.select("td, th"):
        cell.insert_after(" ")
    lines = [" ".join(line.split()) for line in body.get_text().splitlines()]
    text = "\n\n".join(filter(None, lines))
    return {
        "title": hero.h1.get_text(" ", strip=True),
        "date": _date(hero.select_one(".post-info__item--date")),
        "authors": list(dict.fromkeys(filter(None, authors))),
        "kind": "report" if report or pdfs else "analysis",
        "text": text,
        "pdfs": list(dict.fromkeys(pdfs)),
        "external": bool(pdfs and re.match(r"(?:Executive )?Summary\b", text, re.I)),
    }
