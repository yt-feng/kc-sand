"""Tencent Hy-MT2 translation on a GitHub-hosted Linux x64 runner.

Python 3.12+, requests. Run python -m scripts.research_hy --smoke in Actions.
Cache only the verified archive and GGUF, never report text or server output.
"""

from __future__ import annotations

import argparse
import atexit
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import platform
import re
import socket
import subprocess
import sys
import tarfile
import tempfile
import time

import requests


REVISION = "6c541cd9ceb0f6ae60efb2c29fb597a498203db1"
BUILD = "b13721"
CACHE = Path.home() / ".cache" / "kc-sand" / f"hy-mt2-{REVISION[:7]}-{BUILD}"
MODEL = (
    f"https://huggingface.co/tencent/Hy-MT2-1.8B-GGUF/resolve/{REVISION}/Hy-MT2-1.8B-Q4_K_M.gguf",
    "dc5f44fcf1fa496ee7ad725982c0c8c553a4de00259b53af84c4b89fb0c06699",
)
ARCHIVE = (
    f"https://github.com/ggml-org/llama.cpp/releases/download/{BUILD}/llama-{BUILD}-bin-ubuntu-x64.tar.gz",
    "c88b424a2f51751706c078811b5927c11c2d7d22b720678470d06caf86cad8ac",
)

TERMS = {
    "Guggenheim Abu Dhabi": "阿布扎比古根海姆博物馆", "Guggenheim": "古根海姆",
    "Anthropic": "Anthropic 公司", "Claude Code": "Claude Code", "Claude": "Claude",
    "ME Council": "中东全球事务理事会", "AGSIW": "华盛顿阿拉伯海湾国家研究所",
    "Key Messages": "主要观点", "force posture": "兵力部署", "Basing": "基地布局",
    "Eisenkot": "艾森科特", "Kayhan": "《世界报》", "Gulf": "海湾",
    "Gulf Cooperation Council": "海湾阿拉伯国家合作委员会",
    "GCC": "海合会", "MENA": "中东和北非", "UAE": "阿联酋",
    "Middle East Institute": "中东研究所", "MEI": "中东研究所",
    "CENTCOM": "美国中央司令部", "ADNOC": "阿布扎比国家石油公司",
    "Gulf states": "海湾国家", "Abu Dhabi": "阿布扎比",
    "Strait of Hormuz": "霍尔木兹海峡", "Bab el-Mandeb": "曼德海峡",
    "Houthis": "胡塞武装", "Houthi": "胡塞", "Hezbollah": "真主党",
    "Gadi Eisenkot": "加迪·艾森科特", "West Bank": "约旦河西岸",
    "Gaza Strip": "加沙地带", "IRGC": "伊朗伊斯兰革命卫队",
    "Mohammed bin Salman": "穆罕默德·本·萨勒曼",
    "Mohamed bin Zayed": "穆罕默德·本·扎耶德",
}
HAN = re.compile(r"[\u3400-\u9fff]")
OUTPUT_PREFIX = re.compile(r"^(?:\*\*)?(?:简体中文翻译|中文翻译|翻译结果|译文|翻译|Translation)[:：](?:\*\*)?\s*", re.I)


def _artifact(url: str, digest: str) -> Path:
    CACHE.mkdir(parents=True, exist_ok=True)
    target = CACHE / url.rsplit("/", 1)[1]
    if target.is_file():
        with target.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() == digest:
                return target
    tmp = target.with_suffix(".part")
    for attempt in range(3):
        try:
            h = hashlib.sha256()
            with requests.get(url, stream=True, timeout=(15, 120)) as response:
                response.raise_for_status()
                with tmp.open("wb") as f:
                    for data in response.iter_content(1024 * 1024):
                        h.update(data)
                        f.write(data)
            if h.hexdigest() != digest:
                raise ValueError("checksum mismatch")
            tmp.replace(target)
            return target
        except (requests.RequestException, ValueError):
            tmp.unlink(missing_ok=True)
            if attempt == 2:
                raise RuntimeError(f"Failed to download or verify {target.name}") from None
            time.sleep(2 ** (attempt + 1))


def _prompt(source: str) -> str:
    """Hy-MT2's official terminology template, with only applicable entries."""
    terms = [f"{key} 翻译成 {value}" for key, value in TERMS.items()
             if re.search(r"(?<!\w)" + re.escape(key) + r"(?!\w)", source,
                          0 if key.isupper() else re.I)]
    header = "参考下面的翻译：\n" + "\n".join(terms[:8]) + "\n" if terms else ""
    return header + "将以下文本翻译为简体中文，注意只需要输出翻译后的结果，不要额外解释：\n\n" + source


def _split(text: str) -> tuple[str, str]:
    mid = len(text) // 2
    for pattern in (r'(?<=[.?!])\s+(?=[A-Z0-9“"])', r"(?<=[;:,])\s+", r"\s+"):
        cuts = [m.end() for m in re.finditer(pattern, text) if mid // 2 <= m.end() <= 3 * mid // 2]
        if cuts:
            mid = min(cuts, key=lambda i: abs(i - mid))
            break
    return text[:mid], text[mid:]


def _pieces(text: str):
    # Cap bytes as well as characters to stay within the model's per-slot context.
    if len(text.encode("utf-8")) > 1200:
        left, right = _split(text)
        yield from _pieces(left)
        yield from _pieces(right)
    else:
        yield text


def _clean(source: str, value: str) -> str:
    value = re.sub(r"^\s*<think>.*?</think>", "", value, flags=re.S).strip()
    fence = chr(96) * 3
    if value.startswith(fence) and value.endswith(fence):
        value = value.partition("\n")[2][:-3].strip()
    value = OUTPUT_PREFIX.sub("", value).strip()
    if value.startswith(("“", '"')) and value.endswith(("”", '"')) and source[0] not in '“"':
        value = value[1:-1].strip()
    words = re.findall(r"[A-Za-z]{2,}", re.sub(r"https?://\S+", "", source))
    # Only a completed, unchanged proper name or reference may be kept in Latin.
    # Never let this exception hide an empty result or a decoder cut-off.
    name = len(words) <= 7 and all(w[0].isupper() or w in {"al", "bin", "ibn", "de"} for w in words)
    if value and value == source and not HAN.search(value) and (name or re.search(r"https?://\S+", source)):
        return source
    if (not value or re.search(r"<(?:/?think|\|[^>]*\|)>", value)
            or len(value) > max(100, len(source) * 2)
            or (len(words) >= 3 and not HAN.search(value))
            or (len(words) >= 20 and len(HAN.findall(value)) < len(words) * 0.5)
            or re.search(r"(.{5,40})\1{4,}", value)):
        raise ValueError("Incomplete or malformed translation")
    return value


class Translator:
    def __init__(self):
        if not (os.getenv("GITHUB_ACTIONS") == "true" and os.getenv("RUNNER_OS") == "Linux"
                and os.getenv("RUNNER_ENVIRONMENT", "github-hosted") == "github-hosted"
                and sys.platform == "linux" and platform.machine() == "x86_64"):
            raise RuntimeError("Hy-MT2 requires a GitHub-hosted Linux x64 runner")
        archive = _artifact(*ARCHIVE)
        model = _artifact(*MODEL)
        self._temp = tempfile.TemporaryDirectory(prefix="kc-hy-")
        self._process = None
        try:
            root = Path(self._temp.name)
            with tarfile.open(archive, "r:gz") as tar:
                tar.extractall(root, filter="data")
            exe = next(root.rglob("llama-server"))
            libs = {str(lib.parent) for lib in root.rglob("*.so*")}
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            self._base = f"http://127.0.0.1:{port}"
            self._process = subprocess.Popen(
                [str(exe), "-m", str(model), "--host", "127.0.0.1", "--port", str(port),
                 "-ngl", "0", "-t", "4", "-tb", "4", "-np", "4", "-c", "16384",
                 "--jinja", "--alias", "hy-mt", "--no-webui"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                env={"HOME": str(root), "PATH": os.defpath, "OMP_NUM_THREADS": "4",
                     "LD_LIBRARY_PATH": os.pathsep.join(sorted(libs))})
            for _ in range(120):
                if self._process.poll() is not None:
                    raise RuntimeError(f"llama-server exited during startup ({self._process.returncode})")
                try:
                    if requests.get(self._base + "/health", timeout=2).status_code == 200:
                        break
                except requests.RequestException:
                    pass
                time.sleep(1)
            else:
                raise RuntimeError("llama-server startup timeout")
            atexit.register(self.close)
        except BaseException:
            self.close()
            raise

    def close(self):
        atexit.unregister(self.close)
        if self._process and self._process.poll() is None:
            self._process.terminate()
            try:
                self._process.wait(10)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait()
        self._temp.cleanup()

    def _request(self, source: str, seed: int) -> str:
        payload = {
            "model": "hy-mt", "messages": [{"role": "user", "content": _prompt(source)}],
            "temperature": 0.7, "top_k": 20, "top_p": 0.6, "repeat_penalty": 1.05,
            "max_tokens": 1800, "seed": seed,
        }
        try:
            response = requests.post(self._base + "/v1/chat/completions", json=payload,
                                     timeout=(5, 480))
            response.raise_for_status()
            choice = response.json()["choices"][0]
            if choice["finish_reason"] != "stop":
                raise ValueError("Model output truncated")
            result = choice["message"]["content"]
            if not isinstance(result, str):
                raise ValueError("Missing model output")
            return _clean(source, result)
        except (requests.RequestException, KeyError, IndexError, TypeError):
            raise RuntimeError("Hy-MT2 inference failed") from None

    def _translate(self, source: str) -> str:
        for seed in (42, 43):
            try:
                return self._request(source, seed)
            except ValueError:
                continue
        if len(source) < 160:
            raise RuntimeError("Hy-MT2 output failed completeness checks")
        left, right = _split(source)
        return self._translate(left.strip()) + self._translate(right.strip())

    def translate(self, texts: list[str]) -> list[str]:
        groups = []
        pending = {}
        for text in texts:
            group = []
            for line in re.split(r"(\r\n|\n|\r)", text):
                for chunk in _pieces(line):
                    key = chunk.strip()
                    if re.search("[A-Za-z]{2}", key) and not re.fullmatch(r"https?://\S+", key):
                        pending[key] = None
                        group.append((key, True))
                    else:
                        group.append((chunk, False))
            groups.append(group)
        with ThreadPoolExecutor(max_workers=4) as pool:
            translated = dict(zip(pending, pool.map(self._translate, pending), strict=True))
        return ["".join(translated[part] if translate else part for part, translate in group)
                for group in groups]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--smoke", required=True, action="store_true")
    parser.parse_args()
    translator = Translator()
    try:
        print(translator.translate(["The GCC and the Strait of Hormuz",
                                    "The Gulf states are investing in renewable energy."]))
    finally:
        translator.close()
