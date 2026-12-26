"""Collect English think-tank reports and analysis into a private, rolling snapshot."""
import argparse
import hashlib
import json
import os
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

from scripts import research_agsi, research_mec, research_mei


SOURCES = {"mecouncil": research_mec, "agsi": research_agsi, "mei": research_mei}
MAX_HTML = 5 * 1024 * 1024
MAX_PDF = 32 * 1024 * 1024
# Positive controls are requested only during explicit attachment checks.
CONTROLS = {
    "agsi": "https://agsi.org/analysis/chinas-rise-in-iraqs-energy-sector-from-newcomer-to-dominant-player/",
    "mecouncil": "https://mecouncil.org/publication/lessons-learned-by-gcc-states-in-the-2026-us-israel-iran-war/",
}


class Unavailable(ValueError):
    """A fixed error code safe for the public workflow log."""


def allowed(url, hosts):
    try:
        parts = urlsplit(url)
        return (len(url) < 1800 and not re.search(r"[\x00-\x20\\]", url)
                and parts.scheme == "https" and parts.netloc in hosts)
    except ValueError:
        return False


def fetcher(hosts):
    session = requests.Session()
    session.headers.update({"User-Agent": "kc-sand-research/1.0 (+https://github.com/yt-feng/kc-sand)",
                            "Accept-Encoding": "gzip, deflate"})
    last = 0.0

    def get(url, *, pdf=False):
        nonlocal last
        limit = MAX_PDF if pdf else MAX_HTML
        for attempt in range(2):
            current = url
            try:
                for _ in range(4):
                    if not allowed(current, hosts):
                        raise Unavailable("invalid_url")
                    time.sleep(max(0.0, last + 0.7 - time.monotonic()))
                    last = time.monotonic()
                    with session.get(current, stream=True, timeout=(6, 14), allow_redirects=False) as res:
                        if res.is_redirect:
                            current = urljoin(current, res.headers["Location"])
                            continue
                        if res.status_code in (408, 500, 502, 503, 504) and not attempt:
                            break
                        if res.status_code != 200:
                            raise Unavailable(f"http_{res.status_code}")
                        size = res.headers.get("Content-Length", "")
                        if size.isdigit() and int(size) > limit:
                            raise Unavailable("too_large")
                        body = bytearray()
                        for chunk in res.iter_content(65536):
                            if len(body) + len(chunk) > limit:
                                raise Unavailable("too_large")
                            if time.monotonic() - last > 45:
                                raise Unavailable("deadline")
                            body.extend(chunk)
                        if not body or (not pdf and b"cf-chl-" in body[:5000] and b"Just a moment" in body):
                            raise Unavailable("empty_or_challenge")
                        return bytes(body)
                else:
                    raise Unavailable("redirect_limit")
            except requests.RequestException:
                if attempt:
                    raise Unavailable("network") from None
            time.sleep(2)
        raise Unavailable("network")
    return get


def code(error):
    return str(error) if isinstance(error, Unavailable) else type(error).__name__


def validate_pdf(body):
    if not body.startswith(b"%PDF-") or b"%%EOF" not in body[-4096:]:
        raise Unavailable("invalid_pdf")
    info = subprocess.run(["pdfinfo", "-"], input=body, capture_output=True, timeout=20)
    pages = re.search(rb"(?m)^Pages:\s+(\d+)", info.stdout)
    if info.returncode or not pages or int(pages[1]) == 0:
        raise Unavailable("unreadable_pdf")
    return int(pages[1])


def write_pdfs(folder, links, fetch):
    attachments, failures = [], []
    for i, url in enumerate(dict.fromkeys(links)):
        if i >= 3:
            failures.append("attachment_limit")
            break
        try:
            body = fetch(url, pdf=True)
            pages = validate_pdf(body)
            filename = f"original-{i+1}.pdf"
            (folder / filename).write_bytes(body)
            data = dict(url=url, file=filename, pages=pages, bytes=len(body),
                        sha256=hashlib.sha256(body).hexdigest())
            attachments.append(data)
            # Keep the original PDF even for scans without a text layer.
            dest = folder / f"original-{i+1}.txt"
            result = subprocess.run(["pdftotext", "-enc", "UTF-8", "-", str(dest)],
                                    input=body, capture_output=True, timeout=45)
            if result.returncode == 0 and dest.is_file() and len(dest.read_text().strip()) >= 150:
                data["text"] = dest.name
            else:
                dest.unlink(missing_ok=True)
        except Exception as exc:
            failures.append(code(exc))
    return attachments, failures


def parse_mei_index(raw, today):
    """Public MEI links only. Never accept body text, HTML or arbitrary URLs from the index."""
    payload = json.loads(raw)
    checked = date.fromisoformat(payload["checked"])
    if not 0 <= (today - checked).days <= 2 or not 0 < len(payload["items"]) <= 50:
        raise Unavailable("invalid_or_stale_index")
    fallback = {}
    for entry in payload["items"]:
        url = entry["url"]
        path = urlsplit(url).path
        published = date.fromisoformat(entry["date"])
        pdfs = entry.get("pdfs", [])
        if (not allowed(url, research_mei.HOSTS) or not research_mei.ARTICLE.fullmatch(path)
                or published > today or not entry["title"].strip() or len(entry["title"]) > 400
                or any(not allowed(pdf, research_mei.HOSTS)
                       or not re.fullmatch(r"/wp-content/uploads/\d{4}/\d{2}/[^/]+\.pdf", urlsplit(pdf).path, re.I)
                       for pdf in pdfs)):
            raise Unavailable("invalid_index_entry")
        fallback[url] = dict(title=entry["title"].strip(), authors=entry.get("authors", []),
                             date=published.isoformat(), text="", pdfs=pdfs, external=True,
                             kind="report" if path.startswith(("/report/", "/policymemo/")) else "analysis")
    return fallback


def parse_page(module, url, fetch):
    page = BeautifulSoup(fetch(url), "html.parser", from_encoding="utf-8")
    article = module.parse(url, page)
    if not article["title"].strip() or not article["date"]:
        raise Unavailable("missing_metadata")
    date.fromisoformat(article["date"])
    return article


def store_article(parent, url, article, fetch):
    text = article["text"].strip()
    full = len(text) >= 500 and not article.get("external")
    stem = re.sub(r"[^a-z0-9-]+", "-", urlsplit(url).path.strip("/").split("/")[-1].lower())
    name = f"{article['date']}-{stem[:55]}-{hashlib.sha256(url.encode()).hexdigest()[:10]}"
    folder = parent / name
    folder.mkdir(parents=True)
    pdfs, errors = write_pdfs(folder, article["pdfs"], fetch)
    item = {key: article[key] for key in ("date", "kind", "title", "authors")}
    item.update(url=url, folder=folder.relative_to(parent.parent).as_posix(), html_chars=len(text),
                html_status="body" if full else "excerpt" if text else "unavailable",
                pdfs=pdfs, pdf_links=article["pdfs"], pdf_errors=errors,
                source=article.get("source", "publisher"))
    if text:
        (folder / ("article.txt" if full else "excerpt.txt")).write_text(text + "\n")
    (folder / "metadata.json").write_text(json.dumps(item, indent=2, ensure_ascii=False) + "\n")
    return item


def collect(name, root, today, since, *, fetch=None, verify=False, index=""):
    module = SOURCES[name]
    fetch = fetch or fetcher(module.HOSTS)
    status = dict(source=name, discovery="live", items=[], errors=[], outside_window=0)
    errors = status["errors"]
    candidates, fallback = [], {}
    if name == "mei" and index:
        try:
            fallback = parse_mei_index(index, today)
        except Exception as exc:
            status["index_error"] = code(exc)
    try:
        candidates = module.discover(fetch, since=since.isoformat())
        if not candidates:
            raise Unavailable("empty_index")
    except Exception as exc:
        status["discovery_error"] = code(exc)
        status["discovery"] = "supplement" if fallback else "failed"
        if not fallback:
            errors.append("discovery")
    urls = list(dict.fromkeys([*candidates, *fallback]))
    if len(urls) > 60:
        errors.append("candidate_limit")
    status["candidates"] = len(urls)
    blocked = False
    for url in urls[:60]:
        try:
            if not allowed(url, module.HOSTS):
                raise Unavailable("invalid_url")
            try:
                if blocked and url in fallback:
                    raise Unavailable("http_403")
                article = parse_page(module, url, fetch)
            except Exception as exc:
                if url not in fallback:
                    raise
                blocked = code(exc) == "http_403"
                article = dict(fallback[url], source="supplement")
            published = date.fromisoformat(article["date"])
            if published > today:
                raise Unavailable("future_date")
            if published < since:
                status["outside_window"] += 1
                continue
            if url in fallback and not article["pdfs"]:
                article["pdfs"] = fallback[url]["pdfs"]
            item = store_article(root / name, url, article, fetch)
            status["items"].append(item)
            if item["pdf_errors"]:
                errors.append("pdf_download")
            if not item["pdfs"] and not article.get("external") and item["html_status"] != "body":
                errors.append("short_body")
        except Exception as exc:
            errors.append(code(exc))
    if verify and name in CONTROLS:
        try:
            url = CONTROLS[name]
            control = parse_page(module, url, fetch)
            sample = store_article(root / "controls" / name, url, control, fetch)
            status["pdf_check"] = len(sample["pdfs"])
            if not sample["pdfs"]:
                errors.append("pdf_check_failed")
        except Exception as exc:
            errors.append("control_" + code(exc))
    status["items"].sort(key=lambda x: x["date"], reverse=True)
    return status


def write_reports(root, results, today, since):
    summary = [f"## Middle East research · {since} to {today} UTC", "",
               "|Source|Discovery|Items|HTML bodies|PDFs|Link / excerpt only|Errors|",
               "|---|---|---:|---:|---:|---:|---:|"]
    lines = [f"# 中东研报与分析　{since} 至 {today}（UTC）", "",
             "按官网发布日期收录。HTML 正文由站点模板提取，原版附件经 PDF 解析校验。仅有链接或摘要的文章单独标注。"]
    checks = []
    good = True
    for result in results:
        entries = result["items"]
        bodies = sum(it["html_status"] == "body" for it in entries)
        files = sum(len(it["pdfs"]) for it in entries)
        limited = sum(not it["pdfs"] and it["html_status"] != "body" for it in entries)
        msg = ", ".join(sorted(set(result["errors"]))) or "—"
        summary.append(f"|{result['source']}|{result['discovery']}|{len(entries)}|{bodies}|{files}|{limited}|{msg}|")
        good &= not result["errors"]
        lines.append(f"\n## {result['source']} · {result['discovery']}\n")
        for it in entries:
            folder = it["folder"]
            label = "研报" if it["kind"] == "report" else "分析"
            links = [f"[原文]({it['url']})"]
            if it["html_status"] == "body":
                links.append(f"[网页正文]({folder}/article.txt)")
            elif it["html_status"] == "excerpt":
                links.append(f"[网页节选]({folder}/excerpt.txt)")
            for pdf in it["pdfs"]:
                links.append(f"[原版 PDF · {pdf['pages']} 页]({folder}/{pdf['file']})")
                if pdf.get("text"):
                    links.append(f"[PDF 提取文字]({folder}/{pdf['text']})")
            if len(links) == 1:
                links.append("仅链接")
            lines.append(f"- {it['date']} · {label}　{it['title']}　" + " · ".join(links))
        if "pdf_check" in result:
            lines.append(f"\n历史附件抽检另存于 controls/{result['source']}，不计入当期。")
            checks.append(f"\n{result['source']} historical PDF check (excluded): {result['pdf_check']}\n")
    (root / "index.md").write_text("\n".join(lines) + "\n")
    (root / "index.json").write_text(json.dumps(dict(start=str(since), end=str(today), sources=results),
                                              indent=2, ensure_ascii=False) + "\n")
    report = "\n".join(summary + checks) + "\n"
    print(report)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as stream:
            stream.write(report)
    return good


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--days", type=int, default=7, choices=range(1, 32))
    parser.add_argument("--verify-pdfs", action="store_true")
    args = parser.parse_args()
    root = args.output
    root.mkdir(parents=True, exist_ok=False)
    today = datetime.now(timezone.utc).date()
    since = today - timedelta(days=args.days-1)
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [pool.submit(collect, name, root, today, since, verify=args.verify_pdfs,
                               index=os.environ.get("MEI_RESEARCH_INDEX", "")) for name in SOURCES]
        results = [f.result() for f in futures]
    return 0 if write_reports(root, results, today, since) else 1


if __name__ == "__main__":
    raise SystemExit(main())
