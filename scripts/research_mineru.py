"""Extract English PDF text through the shared, durable MinerU task ledger."""
from __future__ import annotations

import hashlib
import io
import os
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit
import zipfile

from bs4 import BeautifulSoup
import requests


_OPTIONS = {"model": "vlm", "language": "en", "ocr": True}
_MAX_ZIP = 128 * 1024 * 1024
_MAX_MARKDOWN = 8 * 1024 * 1024
_LINK = re.compile(r"(!?)\[([^\]\n]*)\]\((?:[^\n()]|\([^()\n]*\))*\)")
_URL = re.compile(r"(?i)\b(?:https?://|www\.)[^\s<>|]+")


def _clean(markdown: str) -> str:
    """Keep paragraphs and table rows as separate translation units."""
    markdown = _LINK.sub(lambda m: "" if m[1] else m[2], markdown)
    markdown = re.sub(r"!\[[^\]\n]*\]\[[^\]\n]*\]", "", markdown)
    markdown = re.sub(r"(?m)^\s*\[[^\]\n]+\]:\s*https?://\S+.*$", "", markdown)
    soup = BeautifulSoup("<article>" + markdown + "</article>", "html.parser")
    for tag in soup.find_all(["img", "svg", "script", "style", "picture"]):
        tag.decompose()
    for table in soup.find_all("table"):
        rows = []
        for row in table.find_all("tr"):
            cells = [c.get_text(" ", strip=True) for c in row.find_all(["th", "td"])]
            if any(cells):
                rows.append(" | ".join(cells))
        table.replace_with("\n\n" + "\n\n".join(rows) + "\n\n")
    for tag in soup.find_all(["br", "p", "li", "h1", "h2", "h3", "h4"]):
        tag.insert_after("\n\n")
    paragraphs = []
    lines = []

    def flush():
        if lines:
            paragraphs.append(" ".join(lines))
            lines.clear()

    for line in soup.get_text().splitlines():
        line = " ".join(_URL.sub("", line).split())
        if not line or re.fullmatch(r"[-| :*_]{3,}", line):
            flush()
            continue
        if line.count("|") >= 2:
            flush()
            paragraphs.append(" | ".join(c.strip() for c in line.strip("|").split("|")))
            continue
        if re.match(r"^(?:#{1,6}|[-+*•]|\d+[.)])\s+", line):
            flush()
        heading = line.startswith("#")
        line = re.sub(r"^(?:#{1,6}|[-+*•])\s+", "", line).replace("**", "").strip()
        if line:
            lines.append(line)
        if heading:
            flush()
    flush()
    if not paragraphs:
        raise ValueError("MinerU result contains no usable text")
    return "\n\n".join(paragraphs)


def _read_result(data: io.BytesIO) -> str:
    """Read only the Markdown member, never extract provider files to disk."""
    with zipfile.ZipFile(data) as archive:
        files = [f for f in archive.infolist() if f.filename.lower().endswith(".md")]
        full = [f for f in files if Path(f.filename).name.lower() == "full.md"]
        candidates = full or files
        if len(candidates) != 1 or not 0 < candidates[0].file_size <= _MAX_MARKDOWN:
            raise ValueError("MinerU Markdown is missing, ambiguous or oversized")
        return _clean(archive.read(candidates[0]).decode("utf-8-sig"))


def _download(url: str) -> str:
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or parsed.username is not None or parsed.port not in (None, 443)
            or not (parsed.hostname == "cdn-mineru.openxlab.org.cn"
                    or parsed.hostname == "mineru.net" or (parsed.hostname or "").endswith(".mineru.net"))):
        raise ValueError("Unexpected MinerU result origin")
    data = io.BytesIO()
    try:
        with requests.get(url, timeout=(15, 60), stream=True, allow_redirects=False) as response:
            if response.status_code != 200:
                raise RuntimeError(f"MinerU result HTTP {response.status_code}")
            for chunk in response.iter_content(128 * 1024):
                if data.tell() + len(chunk) > _MAX_ZIP:
                    raise ValueError("MinerU ZIP exceeds size limit")
                data.write(chunk)
    except requests.RequestException as exc:
        # Signed URLs must never be exposed to logs.
        raise RuntimeError(f"MinerU result download failed ({type(exc).__name__})") from None
    return _read_result(data)


class _HTTP(requests.Session):
    def request(self, method, url, **kwargs):
        kwargs["allow_redirects"] = False
        return super().request(method, url, **kwargs)


def extract(pdf_path: Path) -> str:
    """Resume the same provider task even if the local download name changes."""
    if os.environ["RPT_SCRIPTS"] not in sys.path:
        sys.path.insert(0, os.environ["RPT_SCRIPTS"])
    from mineru_task_ledger import from_environment

    tokens = []
    for key in ("MINER_U", "MINER_U_1", "MINER_U_2", "MINER_U_3", "MINER_U_4"):
        token = os.getenv(key, "").strip()
        if token:
            tokens.append((key, token))
    with pdf_path.open("rb") as src:
        source = hashlib.file_digest(src, "sha256").hexdigest() + ".pdf"
    with _HTTP() as http:
        ledger = from_environment(pdf_path.parent, http, "https://mineru.net", _OPTIONS, tokens)
        rows, status = ledger.run([(pdf_path, source)], timeout=600, interval=10, queue_budget=180)
    if not status["ready_for_generation"] or len(rows) != 1:
        state = "pending" if status["pending"] else "failed"
        raise RuntimeError(f"MinerU task {state}, original task retained")
    return _download(rows[0][1]["full_zip_url"])
