"""English Afkār analyses and reports from the Middle East Council on Global Affairs."""

import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime
from urllib.parse import urljoin, urlsplit


SITE = "https://mecouncil.org"
HOSTS = {"mecouncil.org", "www.mecouncil.org", "b2798871.assetcdn.net"}


def _entries(fetch, section):
    # WP exposes the publish time. Yoast's sitemap lastmod only ranks candidates.
    pattern = re.compile(rf"https://mecouncil\.org/{section}/[^/?#\s]+/?")
    try:
        body = fetch(f"{SITE}/wp-json/wp/v2/{section}?per_page=20&_fields=date,link")
        entries = [(row["date"], row["link"]) for row in json.loads(body)
                   if pattern.fullmatch(row["link"])]
        if entries:
            return entries
    except Exception:
        # Some public mirrors return an HTML challenge instead of the JSON index.
        pass
    root = ET.fromstring(fetch(f"{SITE}/{section}-sitemap.xml"))
    return [(node.findtext("{*}lastmod", ""), node.findtext("{*}loc"))
            for node in root.findall("{*}url")
            if pattern.fullmatch(node.findtext("{*}loc", ""))]


def discover(fetch, since=None):
    candidates = {}
    for section in ("blog_posts", "publication"):
        entries = sorted(_entries(fetch, section), reverse=True)
        if not entries:
            raise ValueError(f"ME Council {section} index empty")
        for i, (date, link) in enumerate(entries[:20]):
            if not i or not since or not date or date[:10] >= since:
                candidates.setdefault(link, date)
    return sorted(candidates, key=candidates.get, reverse=True)


def _date(soup):
    visible = soup.select_one(".download-section .date")
    if visible:
        try:
            return datetime.strptime(visible.get_text(strip=True), "%B %d, %Y").date().isoformat()
        except ValueError:
            pass
    for script in soup.select('script[type="application/ld+json"]'):
        match = re.search(r'"datePublished"\s*:\s*"(\d{4}-\d{2}-\d{2})', script.get_text())
        if match:
            return match[1]
    return ""


def _text(body):
    if not body:
        return ""
    # WordPress wraps multiple <p> and <h3> in an outer <p>. Delimit blocks
    # before flattening, so neither nested paragraphs nor inline links repeat.
    for tag in body.select("script,style,noscript,form,button,.download-wrapper,.content-issue-country"):
        tag.decompose()
    for block in body.select("p,h1,h2,h3,h4,h5,h6,li,blockquote,figcaption,tr,br"):
        block.insert_before("\n")
        block.insert_after("\n")
    for cell in body.select("td,th,sup"):
        cell.insert_after(" ")
    lines = (" ".join(line.split()) for line in body.get_text().splitlines())
    return "\n\n".join(line for line in lines if line)


def parse(url, soup):
    report = urlsplit(url).path.startswith("/publication/")
    title_meta = soup.select_one('meta[property="og:title"][content]')
    title = (title_meta["content"].strip() if title_meta else
             " ".join(tag.get_text(" ", strip=True) for tag in soup.select("h1")))
    selector = ".publication-author-list .name" if report else "h6.authors.pt-serifregular"
    authors = []
    for group in soup.select(selector):
        for node in group.select("a") or [group]:
            name = node.get_text(" ", strip=True)
            if name and name not in authors:
                authors.append(name)

    # Restrict to the paper's download controls. Endnotes often cite PDFs,
    # even on a report page where the publisher has provided no file.
    pdfs = []
    for node in soup.select(".download-section a[href], .download-list a[href]"):
        try:
            link = urlsplit(urljoin(url, node["href"].strip()))
        except ValueError:
            continue
        if link.scheme == "https" and link.netloc in HOSTS and link.path.lower().endswith(".pdf"):
            pdf = link._replace(fragment="").geturl()
            if pdf not in pdfs:
                pdfs.append(pdf)
    body = soup.select_one(".publication-content" if report else
                           "#blog-content-wp .text:not(.content-issue-country)")
    if not title or (not body and not pdfs):
        raise ValueError("missing ME Council article")
    return dict(title=title, date=_date(soup), authors=authors,
                kind="report" if report else "analysis", text=_text(body), pdfs=pdfs)
