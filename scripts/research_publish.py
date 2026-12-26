"""Private handoff between collection, hosted CPU translation and draft delivery."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import urlsplit
import zlib


def sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


class Store:
    # Only ciphertext lives off runner. Object names are authenticated as well.
    prefix = "_private-workflow-handoff/kc-sand-research-v1/"

    def __init__(self):
        import boto3
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        self.cipher = AESGCM(bytes.fromhex(os.environ["SAND_CACHE_KEY"]))
        self.bucket = os.environ["R2_BUCKET"]
        self.client = boto3.client(
            "s3", endpoint_url="https://" + os.environ["R2_ACCOUNT_ID"] + ".r2.cloudflarestorage.com",
            aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"],
            aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"], region_name="auto")

    def get(self, key):
        try:
            data = self.client.get_object(Bucket=self.bucket, Key=self.prefix + key)["Body"].read()
        except self.client.exceptions.NoSuchKey:
            return None
        raw = self.cipher.decrypt(data[:12], data[12:], key.encode())
        return json.loads(zlib.decompress(raw))

    def put(self, key, obj):
        nonce = os.urandom(12)
        raw = zlib.compress(json.dumps(obj, ensure_ascii=False).encode())
        data = nonce + self.cipher.encrypt(nonce, raw, key.encode())
        self.client.put_object(Bucket=self.bucket, Key=self.prefix + key, Body=data)


def external(item):
    """Try a publicly readable original where the institute published an excerpt."""
    from bs4 import BeautifulSoup
    from scripts.collect_research import fetcher
    url = item.get("external_url", "")
    if urlsplit(url).netloc != "thisisbeirut.com.lb":
        return ""
    try:
        soup = BeautifulSoup(fetcher({"thisisbeirut.com.lb"})(url), "html.parser")
        heading = soup.select_one("article h1")
        if not heading or heading.get_text(" ", strip=True).casefold() != item["title"].casefold():
            return ""
        parts = [p.get_text("\n\n", strip=True) for p in soup.select("article .article-paragraph")]
        text = "\n\n".join(parts)
        if len(text) >= max(1500, 1.5 * item["html_chars"]) and len(parts) >= 2:
            return text
    except (ValueError, OSError):
        pass
    return ""


def partition(items, count):
    groups, sizes = [[] for _ in range(count)], [0] * count

    def weight(item):
        return len(item["text"])

    for item in sorted(items, key=weight, reverse=True):
        i = sizes.index(min(sizes))
        groups[i].append(item)
        sizes[i] += weight(item)
    return groups


def prepare(store, run, root):
    index = json.loads((root / "index.json").read_text())
    items, seen = [], set()
    for source in index["sources"]:
        entries = source["items"] + ([source["control"]] if "control" in source else [])
        for item in entries:
            if item.get("pdf_errors") or (not item["pdfs"] and item["html_status"] != "body"
                                           and not item.get("external_url")):
                continue
            if item["url"] in seen:
                continue
            seen.add(item["url"])
            uid = sha(item["url"])
            if store.get(f"done/{uid}"):
                continue
            folder = root / item["folder"]
            item.update(uid=uid, source=source["source"], text_source="html",
                        historical=item is source.get("control"))
            full = external(item) if item.get("external_url") else ""
            page = folder / ("article.txt" if item["html_status"] == "body" else "excerpt.txt")
            item["text"] = full or (page.read_text().strip() if page.exists() else "")
            if not item["text"] and not item["pdfs"]:
                continue
            if full:
                item.update(html_status="body", text_source="external")
            for pdf in item["pdfs"]:
                pdf["raw"] = base64.b64encode((folder / pdf["file"]).read_bytes()).decode()
            items.append(item)
    if not seen and any(source.get("errors") for source in index["sources"]):
        raise ValueError("No complete source records")
    print("Sources", len(seen), "unprocessed", len(items), "URL-set", sha("\n".join(sorted(seen))))
    stage(store, run, items)


def sections(text, limit=15500):
    values = []
    for para in re.split(r"\n\s*\n", text.strip()):
        if values and len(values[-1]) + len(para) + 2 <= limit:
            values[-1] += "\n\n" + para
        else:
            values.append(para)
    return values


def stage(store, run, items):
    units = []
    for item in items:
        read_pdfs(store, item)
        text = item["text"].replace("\\- ", "• ")
        if item["text_source"] == "mineru":
            # A PDF's original title and the author's name are in the masthead.
            rows = text.split("\n\n")
            simple = lambda x: re.sub(r"[^a-z0-9]", "", x.lower())
            for idx, row in enumerate(rows[:4]):
                if simple(row) == simple(item["title"]):
                    rows = rows[idx+1:]
                    break
            text = "\n\n".join(rows)
        segments = sections(text)
        for n, segment in enumerate(segments):
            units.append(dict(item, ordinal=n, segments=len(segments), text=segment))
    count = min(len(units), 12, (sum(len(i["text"]) for i in units) + 33999) // 34000)
    shards = list(range(count))
    for i, group in enumerate(partition(units, count)):
        store.put(f"runs/{run}/source/{i}", group)
    store.put(f"runs/{run}/manifest", {"shards": shards, "count": len(items)})
    if os.getenv("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as handle:
            print("shards=" + json.dumps(shards), file=handle)
            print("count=" + str(len(items)), file=handle)


def read_pdfs(store, item):
    from scripts.research_mineru import extract
    sources = []
    for pdf in item["pdfs"]:
        raw = base64.b64decode(pdf.pop("raw"), validate=True)
        digest = hashlib.sha256(raw).hexdigest()
        if digest != pdf["sha256"]:
            raise ValueError("PDF content mismatch")
        key = "pdf/" + digest
        text = store.get(key)
        if not text:
            with tempfile.TemporaryDirectory() as temp:
                path = Path(temp) / (digest + ".pdf")
                path.write_bytes(raw)
                text = extract(path)
            if len(text) < 150:
                raise ValueError("No usable MinerU output")
            store.put(key, text)
        sources.append(text)
    if sources:
        item["mineru"] = "\n\n".join(sources)
        if item["html_status"] != "body" or len(item["mineru"]) >= len(item["text"]) * .82:
            item.update(text=item["mineru"], text_source="mineru")
        print("MinerU PDFs", len(sources), "extracted characters", len(item["mineru"]), flush=True)
    if not item["text"]:
        raise ValueError("Missing source text")


def translate(store, run, shard):
    from scripts.research_hy import Translator, REVISION
    engine = None
    group = store.get(f"runs/{run}/source/{shard}")
    if not group:
        raise ValueError("Missing translation input")
    for n, item in enumerate(group):
        key = "mt/hy1/" + sha("\n".join([REVISION, item["title"], item["text"]]))
        result = store.get(key)
        if not result:
            engine = engine or Translator()
            result = engine.translate([item["title"], item["text"]])
            if not re.search("[一-鿿]", result[1]) or not result[0].strip():
                raise ValueError("Missing Chinese translation")
            store.put(key, result)
        item["zh_title"], item["zh_text"] = result
        print("Translated", n + 1, "of", len(group), "characters", len(item["zh_text"]), flush=True)
    store.put(f"runs/{run}/zh/{shard}", group)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=["prepare", "translate", "bundle", "deliver"])
    parser.add_argument("--run", default=os.getenv("GITHUB_RUN_ID", ""))
    parser.add_argument("--root", type=Path)
    parser.add_argument("--shard", type=int)
    args = parser.parse_args()
    if not re.fullmatch("[0-9]{6,20}", args.run):
        raise SystemExit("Invalid run")
    store = Store()
    if args.stage == "prepare":
        prepare(store, args.run, args.root)
    elif args.stage == "translate":
        translate(store, args.run, args.shard)
    elif args.stage == "bundle":
        bundle(store, args.run, args.root)
    else:
        publish(store, args.run)


def document(title, body):
    from html import escape
    return f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(title)}</title>
<style>
body{{max-width:720px;margin:0 auto;padding:24px 18px 60px;color:#152f36;
font:16px/1.7 -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif}}
a{{color:#175755;text-decoration:none}}img{{display:block;width:100%;border-radius:6px}}
h1{{font-size:28px;margin:8px 0}}small{{color:#61797b}}a.row{{display:grid;align-items:center;
grid-template-columns:30% 1fr;gap:20px;border-bottom:1px solid #ddd;padding:18px 0}}
.row b{{display:block;font-size:17px;line-height:1.5}}.row:hover b{{text-decoration:underline}}
@media(max-width:480px){{a.row{{gap:12px}}.row b{{font-size:15px}}small{{font-size:12px}}}}
</style><body>{body}</body></html>'''


def combine(units):
    by_id = {}
    for unit in units:
        by_id.setdefault(unit["uid"], []).append(unit)
    items = []
    for group in by_id.values():
        group.sort(key=lambda u: u["ordinal"])
        first = group[0]
        if [u["ordinal"] for u in group] != list(range(first["segments"])):
            raise ValueError("Incomplete document")
        items.append(dict(first, zh_text="\n\n".join(u["zh_text"] for u in group)))
    return items


def bundle(store, run, root):
    from html import escape
    from scripts.research_layout import render, cover, SOURCES
    manifest = store.get(f"runs/{run}/manifest")
    if not manifest:
        raise ValueError("Missing manifest")
    items = []
    for shard in manifest["shards"]:
        items.extend(store.get(f"runs/{run}/zh/{shard}") or [])
    items = combine(items)
    if not items or len(items) != manifest["count"] or len({i["uid"] for i in items}) != len(items):
        raise ValueError("Incomplete or duplicate input")
    items.sort(key=lambda item: (item["date"], item["uid"]), reverse=True)
    titles = json.loads(os.getenv("SAND_EDITORIAL_TITLES") or "{}")
    output, index = [], []
    name = "旅客马爷爷 · 中东观察"
    links = [f"# {name}\n"]
    rows = [f"<small>中东研究　 /　 中文机译</small><h1>{name}</h1><p>收录 {len(items)} 篇　·　按原文发布日期排序</p>"]
    for n, item in enumerate(items, 1):
        uid = item["uid"]
        if titles.get(uid[:10]):
            item["title_lines"] = titles[uid[:10]].split("|")
            title = "".join(item["title_lines"])
        else:
            title = item["zh_title"]
        item["zh_title"] = title
        base = f'{n:02d}-{item["source"]}-{item["date"]}'
        folder = root / base
        folder.mkdir(parents=True, exist_ok=True)
        image = cover(item, folder / "cover.jpg")
        encoded = base64.b64encode(image.read_bytes()).decode()
        articles = render(item, max_bytes=18_000)
        preview = ['<a href="../index.html">← 返回目录</a><br><br><img src="cover.jpg" alt=""><br>']
        for part, article in enumerate(articles, 1):
            if len(articles) > 1:
                numbered = dict(item, sequence=f"{part}/{len(articles)}")
                image = cover(numbered, folder / f"part-{part}.jpg")
                encoded = base64.b64encode(image.read_bytes()).decode()
            article.update(key=f"{uid}-{part}", cover_b64=encoded)
            if item["text_source"] == "external":
                article.update(content_source_url=item["external_url"])
            preview.append(article["content"])
        output.append(dict(uid=uid, articles=articles))
        preview.append(f'<p><a href="{escape(articles[0]["content_source_url"])}">阅读英文原文 ↗</a></p>')
        (folder / "index.html").write_text(document(title, "\n".join(preview)))
        (folder / "zh.txt").write_text(title + "\n\n" + item["zh_text"] + "\n")
        if item.get("mineru"):
            (folder / "mineru.txt").write_text(item["mineru"])
        label = "往期" if item["historical"] else "节选" if item["html_status"] == "excerpt" and item["text_source"] == "html" else ""
        info = " · ".join(filter(None, [item["date"], SOURCES[item["source"]][0], label,
                                        "PDF" if item.get("mineru") else ""]))
        rows.append(f'<a class="row" href="{base}/index.html"><img src="{base}/cover.jpg" alt="">'
                    f'<div><small>{info}</small><b>{escape(title)}</b></div></a>')
        links.append(f'- {info}　[{title}]({base}/index.html)　[纯文本]({base}/zh.txt)')
        index.append(dict(date=item["date"], title=title, url=item["url"], source=item["source"],
                          source_title=item["title"], source_type=item["text_source"], label=label,
                          folder=base, characters=len(item["zh_text"]), pdfs=len(item["pdfs"]),
                          parts=len(articles)))
    (root / "index.html").write_text(document(name, "\n".join(rows)))
    (root / "index.md").write_text("\n".join(links) + "\n")
    (root / "index.json").write_text(json.dumps(index, indent=2, ensure_ascii=False))
    store.put(f"runs/{run}/articles", output)
    print("Sources", len(items), "parts", sum(i["parts"] for i in index), "characters",
          sum(i["characters"] for i in index), "PDFs", sum(i["pdfs"] for i in index),
          "excerpts", sum(i["label"] == "节选" for i in index))


def publish(store, run):
    from scripts.research_drafts import deliver
    groups = store.get(f"runs/{run}/articles")
    if not groups:
        raise ValueError("Missing draft payload")
    # Keep the exact partition boundaries across interrupted deliveries even
    # if next day's copy of the same URL was edited by the publisher.
    for group in groups:
        key = "editions/" + group["uid"]
        original = store.get(key)
        if original:
            group["articles"] = original
        else:
            store.put(key, group["articles"])
    articles = [a for group in groups for a in group["articles"]]
    result = deliver(articles, store)
    for group in groups:
        parts = [a["key"] for a in group["articles"]]
        if not all((store.get(f"receipts/{key}.json") or {}).get("verified") for key in parts):
            raise ValueError("Missing readback")
        store.put("done/" + group["uid"], {"run": run, "parts": parts})
    print("Verified", len(groups), "sources", result)


if __name__ == "__main__":
    main()
