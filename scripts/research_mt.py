"""English to Simplified Chinese on a hosted CPU runner, without a translation API.

Install scripts/mt-requirements.txt. Run python -m scripts.research_mt --smoke
to download the pinned model, verify it and translate public test sentences.

Helsinki-NLP/opus-mt-en-zh (Apache-2.0), converted to int8 by Zoowr. The
converter's manifest pins original revision 408d9bc410a388e1d9aef112a2daba955b945255.
No model repository code is executed. Documents are never sent to the download host.
"""
import hashlib
import re
import time
from pathlib import Path

REVISION = "ab1bacf09e2b2666025328d0dbf109503df2cf95"
MODEL = "Zoowr/opus-mt-en-zh-ct2-int8"
CACHE = Path.home() / ".cache" / "kc-sand" / ("opus-en-zh-" + REVISION[:7])
SHA256 = {
    "config.json": "72901fbd8abd89fb5cf4a388f26fc681f5c4c58a1e1a88b30b879f107270e7ee",
    "model.bin": "327584c20bb83c7e89d595bcfa30b6ef3771c10816f707e892c4bbb1f808a8fb",
    "shared_vocabulary.json": "4821251fdc0a6c9e889837b42427a90cb3240f71aef89681a5a6de525182a634",
    "source.spm": "5775ddc9e3ff2fae91554da56468ad35ff56edaba870fea74447bc7234bfdaa8",
    "target.spm": "81dc94efa84e4025ef38d25d5d07429fe41e3eb29d44003f1db6fe98487b0052",
    "LICENSE": "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30",
}


def _model_files():
    import requests

    CACHE.mkdir(parents=True, exist_ok=True)
    for name, digest in SHA256.items():
        dest = CACHE / name
        if dest.is_file():
            with dest.open("rb") as handle:
                if hashlib.file_digest(handle, "sha256").hexdigest() == digest:
                    continue
        temp = dest.with_suffix(".partial")
        for attempt in range(3):
            try:
                url = f"https://huggingface.co/{MODEL}/resolve/{REVISION}/{name}"
                with requests.get(url, stream=True, timeout=(12, 90)) as response:
                    response.raise_for_status()
                    sha = hashlib.sha256()
                    with temp.open("wb") as handle:
                        for chunk in response.iter_content(256 * 1024):
                            if handle.tell() + len(chunk) > 80_000_000:
                                raise ValueError("download size exceeded")
                            sha.update(chunk)
                            handle.write(chunk)
                if sha.hexdigest() != digest:
                    raise ValueError("unexpected download digest")
                temp.replace(dest)
                break
            except (requests.RequestException, OSError, ValueError) as exc:
                temp.unlink(missing_ok=True)
                if attempt == 2:
                    # Download redirects may contain a signed URL.
                    raise RuntimeError(f"model asset {name} unavailable ({type(exc).__name__})") from None
                time.sleep(2 ** attempt)


# Give common regional abbreviations the same context as the full English text.
EXPAND = {
    "GCC": "Gulf Cooperation Council", "MENA": "Middle East and North Africa",
    "UAE": "United Arab Emirates", "KSA": "Saudi Arabia", "US": "United States",
    "U.S.": "United States", "UK": "United Kingdom", "AI": "artificial intelligence",
    "IMF": "International Monetary Fund", "LNG": "liquefied natural gas",
    "AGSI": "Arab Gulf States Institute", "MEI": "Middle East Institute",
    "Houthis": "Houthi group", "IRGC": "Iranian Revolutionary Guard Corps",
}
_ABBR = re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, EXPAND)) + r")(?!\w)")
_TERMS = {
    "海湾阿拉伯国家合作委员会": "海合会", "海湾合作委员会": "海合会", "海湾合作理事会": "海合会",
    "阿拉伯联合酋长国": "阿联酋", "阿拉伯联合大公国": "阿联酋",
    "中东研究院": "中东研究所", "中东和北非": "中东北非",
    "沙乌地阿拉伯": "沙特阿拉伯", "沙特阿拉伯阿拉伯": "沙特阿拉伯", "卡达": "卡塔尔",
    "荷姆兹海峡": "霍尔木兹海峡", "霍尔穆兹海峡": "霍尔木兹海峡",
    "阿布达比": "阿布扎比", "杜拜": "迪拜", "巴林岛王国": "巴林王国",
    "胡塞集团": "胡塞武装", "胡塞组织": "胡塞武装", "胡塞运动": "胡塞武装",
    "侯赛组织": "胡塞武装", "伊朗革命卫队": "伊朗伊斯兰革命卫队",
    "唐纳德·川普": "唐纳德·特朗普", "川普总统": "特朗普总统",
    "内塔尼雅胡": "内塔尼亚胡",
}
_LABELS = {
    "executive summary": "内容提要", "overview": "概述", "introduction": "引言",
    "summary": "摘要", "abstract": "摘要", "conclusion": "结论", "conclusions": "结论",
    "background": "背景", "key takeaways": "要点", "key findings": "主要发现",
    "recommendations": "建议", "policy recommendations": "政策建议", "endnotes": "尾注",
    "notes": "注释", "references": "参考资料", "bibliography": "参考文献", "appendix": "附录",
    "middle east institute": "中东研究所", "arab gulf states institute": "阿拉伯海湾国家研究所",
    "middle east council on global affairs": "中东全球事务理事会",
}
_BOUNDARY = re.compile(r"""[.!?]+[”’"')\]]*\s+""")
_INITIAL = re.compile(r"(?:\b[A-Za-z]\.|\b(?:Dr|Mr|Mrs|Ms|Sen|Gen|No|Fig|Prof|St|Jr|Sr|Lt|Col|vs|e\.g|i\.e)\.)$", re.I)
_LITERAL = re.compile(r"(\r\n|\r|\n|https?://[^\s<>]+|[\w.+-]+@[\w.-]+\.\w+|\[\d{1,4}\])")
_CJK = r"\u3400-\u9fff"
_MAX_TOKENS = 132
_MAX_DECODE = 320


def _sentences(text):
    """One sentence per translation unit. Do not pass multi-sentence prose to OPUS."""
    start = 0
    for match in _BOUNDARY.finditer(text):
        if _INITIAL.search(text[start:match.start() + 1]):
            continue
        yield text[start:match.end()].strip()
        start = match.end()
    if text[start:].strip():
        yield text[start:].strip()


def _split(text):
    """Prefer a clause boundary near the centre. Both halves are always retained."""
    mid = len(text) // 2
    for pattern in (r"[,;:—]\s+", r"\s+"):
        candidates = [m.end() for m in re.finditer(pattern, text)
                      if len(text) * 0.22 < m.end() < len(text) * 0.78]
        if candidates:
            mid = min(candidates, key=lambda pos: abs(mid - pos))
            break
    return text[:mid].strip(), text[mid:].strip()


def _clean(text):
    for term, replacement in _TERMS.items():
        text = text.replace(term, replacement)
    text = re.sub(r"(?<=[%s]) +(?=[%s])" % (_CJK, _CJK), "", text.strip())
    text = re.sub(r"\s*([，。！？、：；）])\s*", r"\1", text)
    text = re.sub(r"(?<!\d)[,;:!?]|[,;:!?](?!\d)",
                  lambda m: m[0].translate(str.maketrans(",;:!?", "，；：！？")), text)
    text = re.sub(r"(?<=[\u3400-\u9fff\d])\.(?=[”’）]?\Z)", "。", text)
    return re.sub(r"([，：；！？]) +", r"\1", text)


def _join(parts):
    result = ""
    for part in parts:
        if not part:
            continue
        if result and result[-1].isascii() and result[-1].isalnum() and part[0].isascii() and part[0].isalnum():
            result += " "
        result += part
    return result


class Translator:
    """One engine instance per job; inputs and outputs retain alignment and paragraph breaks."""

    def __init__(self):
        import ctranslate2
        import sentencepiece
        from opencc import OpenCC

        _model_files()
        self._engine = ctranslate2.Translator(str(CACHE), device="cpu", compute_type="int8",
                                               inter_threads=2, intra_threads=2)
        self._source = sentencepiece.SentencePieceProcessor(model_file=str(CACHE / "source.spm"))
        self._target = sentencepiece.SentencePieceProcessor(model_file=str(CACHE / "target.spm"))
        self._simplify = OpenCC("t2s").convert
        self._memory = {}

    def _units(self, sentence):
        normal = _ABBR.sub(lambda m: EXPAND[m[0]], sentence)
        tokens = self._source.encode(normal, out_type=str)
        if len(tokens) > _MAX_TOKENS:
            for half in _split(sentence):
                yield from self._units(half)
        else:
            yield sentence, [">>cmn_Hans<<", *tokens, "</s>"]

    def _run(self, pending, depth=0):
        # CTranslate2 sorts by length to reduce padding, returning results in input order.
        pairs = list(pending.items())
        retry = {}
        replacements = {}
        for offset in range(0, len(pairs), 384):
            batch = pairs[offset:offset + 384]
            outputs = self._engine.translate_batch(
                [tokens for _, tokens in batch], beam_size=3, max_input_length=0,
                batch_type="tokens", max_batch_size=900, max_decoding_length=_MAX_DECODE,
                no_repeat_ngram_size=6, replace_unknowns=True,
            )
            for (source, tokens), output in zip(batch, outputs, strict=True):
                pieces = output.hypotheses[0]
                zh = self._target.decode_pieces([p for p in pieces if p not in {"</s>", "<pad>", "<unk>"}])
                zh = _clean(self._simplify(zh))
                bad = (not zh or len(pieces) >= _MAX_DECODE - 1
                       or (len(tokens) > 28 and len(zh) < len(tokens) * 0.23)
                       or (len(tokens) > 20 and not re.search(f"[{_CJK}]", zh)))
                if bad and depth < 3 and len(source) > 12:
                    children = [unit for half in _split(source) for unit in self._units(half)]
                    replacements[source] = [child for child, _ in children]
                    retry.update(children)
                elif bad:
                    raise ValueError("MT returned empty, truncated or untranslated output")
                else:
                    self._memory[source] = zh
        if retry:
            self._run(retry, depth + 1)
            for source, children in replacements.items():
                self._memory[source] = _join(self._memory[child] for child in children)

    def translate(self, texts: list[str]) -> list[str]:
        if not isinstance(texts, list) or any(not isinstance(text, str) for text in texts):
            raise TypeError("Expected a list of strings")
        layouts, pending = [], {}
        for text in texts:
            parts = []
            for n, part in enumerate(_LITERAL.split(text)):
                if n % 2 or not re.search(r"[A-Za-z]", part):
                    parts.append((False, part))
                    continue
                for sentence in _sentences(part):
                    label = _LABELS.get(sentence.lower().rstrip(":"))
                    if label:
                        parts.append((False, label))
                        continue
                    for unit, tokens in self._units(sentence):
                        parts.append((True, unit))
                        if unit not in self._memory:
                            pending[unit] = tokens
            layouts.append(parts)
        self._run(pending)
        return [_join(self._memory[value] if translatable else value
                      for translatable, value in parts) for parts in layouts]


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--smoke", action="store_true", required=True)
    parser.parse_args()
    samples = ["The UAE and Saudi Arabia are members of the GCC.",
               "The Strait of Hormuz is a major route for oil and LNG exports.",
               "Gulf countries are investing in clean energy.\n\nThis report examines regional trade."]
    results = Translator().translate(samples)
    if not all(re.search(f"[{_CJK}]", item) for item in results) or "\n\n" not in results[-1]:
        raise ValueError("MT smoke check failed")
    print(*results, sep="\n")
