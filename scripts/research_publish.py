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
        return max(len(item["text"]), 2600 * sum(x["pages"] for x in item["pdfs"]))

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
            if full:
                item.update(html_status="body", text_source="external")
            for pdf in item["pdfs"]:
                pdf["raw"] = base64.b64encode((folder / pdf["file"]).read_bytes()).decode()
            items.append(item)
    count = min(6, (len(items) + 3) // 4)
    shards = list(range(count))
    for i, group in enumerate(partition(items, count)):
        store.put(f"runs/{run}/source/{i}", group)
    store.put(f"runs/{run}/manifest", {"shards": shards, "count": len(items)})
    print("Sources", len(seen), "unprocessed", len(items), "URL-set", sha("\n".join(sorted(seen))))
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
    from scripts.research_mt import Translator, REVISION
    engine = None
    group = store.get(f"runs/{run}/source/{shard}")
    if not group:
        raise ValueError("Missing translation input")
    for n, item in enumerate(group):
        read_pdfs(store, item)
        key = "mt/v1/" + sha("\n".join([REVISION, item["title"], item["text"]]))
        result = store.get(key)
        if not result:
            engine = engine or Translator()
            result = engine.translate([item["title"], item["text"]])
            if not all(re.search("[一-鿿]", part) for part in result):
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


if __name__ == "__main__":
    main()
