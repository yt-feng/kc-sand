"""Mobile typesetting and original, locally drawn covers for 旅客马爷爷."""

from functools import lru_cache
from html import escape
from pathlib import Path
import re
from urllib.parse import urlsplit


BRAND = "旅客马爷爷"
# Full HTML, including inline styles and entity expansion, counts toward the limit.
MAX_CHARS = 19_400
MAX_BYTES = 950_000
SOURCES = {
    "mecouncil": ("ME Council", "中东全球事务理事会", "#175755", "#0C2832", "#4D8B83"),
    "agsi": ("AGSI", "阿拉伯海湾国家研究所", "#234B73", "#101F39", "#647FA4"),
    "mei": ("MEI", "美国中东研究所", "#744046", "#271F36", "#AB6963"),
}


def _plain(text):
    return " ".join(text.split())


def _fit(text, width):
    if len(text) <= width:
        return text
    return text[:width - 1].rstrip("，。；：、 ,-") + "…"


def _excerpt(item):
    return item.get("html_status") == "excerpt" and item.get("text_source", "html") == "html"


def _head(item, part):
    code, source, ink, *_ = SOURCES[item["source"]]
    kind = "研究报告" if item["kind"] == "report" else "智库分析"
    if item.get("historical"):
        kind = "往期" + kind
    authors = " · ".join(_plain(a) for a in item.get("authors", []) if a.strip())
    byline = escape(authors or source)
    return (
        '<section style="padding:0 5px;color:#24353C;font-size:16px;line-height:1.85;'
        'text-align:left;word-break:break-word;">'
        f'<section style="padding:16px 15px 15px;background-color:#F7F4ED;border-top:4px solid {ink};'
        'margin:0 0 23px;">'
        f'<p style="margin:0 0 10px;font-size:13px;color:{ink};font-weight:bold;">'
        f'{BRAND}　·　中东观察　/　{kind}{part}</p>'
        f'<p style="margin:0 0 12px;font-size:22px;font-weight:bold;color:#172831;line-height:1.46;">'
        f'{escape(_plain(item["zh_title"]))}</p>'
        f'<p style="margin:0;font-size:13px;line-height:1.7;color:#596263;">'
        f'{byline}<br/>{code}　·　{escape(item["date"])}</p></section>'
    )


def _foot(item):
    code, source, ink, *_ = SOURCES[item["source"]]
    return (
        '<section style="border-top:1px solid #D6D7CC;margin-top:27px;padding-top:13px;'
        'font-size:13px;line-height:1.72;color:#647172;">'
        f'<strong style="color:{ink};">{source}　·　{code}</strong><br/>'
        f'{escape(_plain(item["title"]))}'
        '<p style="margin:10px 0 0;">本文为机器翻译，观点归原作者所有。'
        '点击「阅读原文」查看英文出处。</p></section></section>'
    )


def _block(text, ink):
    heading = re.match(r"^#{1,4}\s+", text)
    if heading or (3 <= len(text) <= 24 and not re.search(r"[。！？；，、.?!：:／/\[\]【】]", text)
                   and not text[0].isdigit()):
        label = text[heading.end():] if heading else text
        return (f'<p style="margin:23px 0 12px;padding-left:10px;border-left:3px solid #C48C45;'
                f'color:{ink};line-height:1.5;font-size:18px;font-weight:bold;">'
                f'{escape(label, quote=False)}</p>')
    return f'<p style="margin:0 0 16px;">{escape(text, quote=False)}</p>'


def _paragraphs(text):
    # Short paragraphs are comfortable on phones. Keep sentence punctuation intact.
    for para in re.split(r"\n\s*\n", text.strip()):
        para = para.strip()
        if not para:
            continue
        while len(para) > 420:
            cut = max(para.rfind(c, 165, 375) for c in "。？！；!?")
            if cut == -1:
                cut = max(para.rfind(c, 165, 375) for c in "，, ")
            cut = cut + 1 if cut >= 0 else 375
            while cut < len(para) and para[cut] in "”’》）】":
                cut += 1
            yield para[:cut]
            para = para[cut:]
        if para:
            yield para


def _cost(html):
    return len(html), len(html.encode("utf-8"))


def _groups(blocks, envelope, max_bytes):
    chars, size = _cost(envelope)
    chars, size = MAX_CHARS - chars, max_bytes - size
    # Split only at a paragraph boundary. Then balance a short last instalment.
    groups = [[]]
    used_chars = used_bytes = 0
    for entry in blocks:
        nc, nb = _cost(entry[1])
        if nc > chars or nb > size:
            raise ValueError("article metadata and a single paragraph exceed the configured limit")
        if used_chars + nc > chars or used_bytes + nb > size:
            groups.append([])
            used_chars = used_bytes = 0
        groups[-1].append(entry)
        used_chars += nc
        used_bytes += nb
    if len(groups) > 1:
        prev, last = groups[-2:]
        pchars, pbytes = _cost("".join(b for _, b in prev))
        while len(prev) > 1:
            nc, nb = _cost(prev[-1][1])
            if used_chars + nc > chars or used_bytes + nb > size:
                break
            if max((pchars - nc) / chars, (pbytes - nb) / size) < max(used_chars / chars, used_bytes / size):
                break
            last.insert(0, prev.pop())
            used_chars += nc
            used_bytes += nb
            pchars -= nc
            pbytes -= nb
    return groups


def render(item, *, max_bytes=MAX_BYTES):
    """Produce one or more upload-ready article bodies without the media ID."""
    code, _, ink, *_ = SOURCES[item["source"]]
    title = _plain(item["zh_title"])
    url = urlsplit(item["url"])
    if url.scheme != "https" or not url.hostname or url.username or url.password:
        raise ValueError("invalid article link")
    blocks = [(t, _block(t, ink)) for t in _paragraphs(item["zh_text"])]
    if not title or not blocks:
        raise ValueError("missing Chinese translation")
    excerpt = _excerpt(item)
    note = ('<p style="margin:0 0 16px;color:#8D5727;font-size:14px;">'
            '本文仅翻译来源机构公开的节选。</p>' if excerpt else "")
    foot = _foot(item)
    max_bytes = min(max_bytes, MAX_BYTES)
    groups = _groups(blocks, _head(item, "　（999/999）") + note + foot, max_bytes)
    count = len(groups)
    draft = []
    for n, group in enumerate(groups, 1):
        suffix = f"（{n}/{count}）" if count > 1 else ""
        prefix = "节选｜" if excerpt else "往期｜" if item.get("historical") else ""
        headline = prefix + _fit(title, 35 - len(prefix) - len(suffix)) + suffix
        body = _head(item, "　" + suffix if suffix else "") + note + "".join(b for _, b in group) + foot
        if len(body) > MAX_CHARS or len(body.encode("utf-8")) > max_bytes:
            raise ValueError("draft exceeds configured limits")
        lead = next((p for p, _ in group if len(p) >= 25), group[0][0])
        lead = re.split(r"(?<=[。！？])", _plain(lead), maxsplit=1)[0]
        digest = _fit(f"{code} · {'节选' if excerpt else '中东观察'}｜{lead}", 90)
        draft.append(dict(title=headline, author=BRAND, digest=digest,
                          content=body, content_source_url=item["url"]))
    return draft


@lru_cache(maxsize=24)
def _font(size, bold=False):
    from PIL import ImageFont
    weight = "Bold" if bold else "Regular"
    cjk = Path(f"/usr/share/fonts/opentype/noto/NotoSansCJK-{weight}.ttc")
    if cjk.is_file():
        # The Simplified Chinese face is the third member of Noto's CJK collection.
        return ImageFont.truetype(str(cjk), size, index=2)
    heiti = Path("/System/Library/Fonts") / ("STHeiti Medium.ttc" if bold else "STHeiti Light.ttc")
    if heiti.is_file():
        return ImageFont.truetype(str(heiti), size)
    raise RuntimeError("Install fonts-noto-cjk to create Chinese covers")


def _title_lines(title, preferred=None):
    if preferred and len(preferred) <= 3 and "".join(preferred) == title:
        for size in range(68, 34, -2):
            font = _font(size, True)
            if all(line and font.getlength(line) <= 540 for line in preferred):
                return font, preferred
    # Keep all lettering within the centered 600px square as well as the wide crop.
    for size in range(68, 34, -2):
        font = _font(size, True)
        widths = [font.getlength(c) for c in title]
        count = max(1, int((sum(widths) + 535) // 536))
        if count > 3:
            continue
        lines = []
        start = 0
        for k in range(count - 1):
            target = sum(widths[start:]) / (count - k)
            choices = []
            for end in range(start + 1, len(title)):
                width = sum(widths[start:end])
                if width > 540:
                    break
                penalty = 0
                if title[end] in "，。！？、：；）】》”!?.,:;)" or title[end-1] in "（“《【(":
                    penalty += 300
                if title[end-1] in "，、： ":
                    penalty -= 24
                if re.fullmatch(r"[A-Za-z0-9]{2}", title[end-1:end+1]):
                    penalty += 90
                choices.append((abs(width - target) + penalty, end))
            if not choices:
                break
            end = min(choices)[1]
            lines.append(title[start:end].strip())
            start = end
        lines.append(title[start:].strip())
        if all(line and font.getlength(line) <= 545 for line in lines):
            return font, lines
    # Dense punctuation can rule out the preferred line breaks above.
    # A capped 35-character title always fits three 12-character CJK lines.
    return _font(36, True), [title[i:i+12].strip() for i in range(0, len(title), 12)]


def _coast(draw, dark, mid, gold):
    """Two sides of a Gulf harbour, tradewind towers and a contemporary skyline."""
    # Striated setting sun.
    for r in (128, 146):
        draw.ellipse((206-r, 246-r, 206+r, 246+r), outline=mid, width=2)
    draw.ellipse((97, 137, 315, 355), fill=gold)
    for y in range(244, 356, 12):
        draw.line((95, y, 316, y), fill=dark, width=1 + (y - 244) // 20)
    # Distant mountains and reflected light.
    draw.polygon([(0,300),(90,256),(140,306),(214,284),(307,356),(406,405),(500,486),
                  (855,486),(1080,413),(1180,329),(1250,351),(1410,269),(1410,503),(0,503)], fill=mid)
    draw.line((0, 503, 1410, 503), fill=gold, width=2)
    for i in range(11):
        x, y = 187 + (i * 43) % 65, 511 + i * 8
        draw.line((x-90+i*3, y, x+99-i*7, y), fill=mid, width=3)
        draw.line((x-14, y, x+14+i%4*8, y), fill=gold, width=2)
    # Old waterfront of windcatchers, courtyards and archways.
    for x, y, w in ((0,347,102), (94,394,105), (185,361,103), (282,426,103), (359,466,74)):
        draw.rectangle((x,y,x+w,501), fill=dark)
        draw.rectangle((x,y,x+w,y+4), fill=gold)
        for a in range(x+12, x+w-14, 22):
            draw.rounded_rectangle((a,y+16,a+10,y+38),radius=5,fill=mid)
    for x, y in ((40,210),(227,301)):
        draw.rectangle((x,y,x+45,y+136),fill=dark)
        draw.rectangle((x-5,y-5,x+50,y+1),fill=dark)
        for a in range(x+6,x+42,9):
            draw.rectangle((a,y+8,a+4,y+42),fill=mid)
        for offset in (9,42):
            draw.line((x-8,y+offset,x+53,y+offset),fill=dark,width=4)
    # Modern glass towers on the opposite shore.
    for x,w,y in ((985,29,456),(1024,38,392),(1070,55,306),(1134,60,228),
                  (1204,33,339),(1247,55,158),(1311,36,277),(1358,58,217)):
        draw.rectangle((x,y,x+w,501),fill=dark)
        draw.polygon([(x,y),(x+w,y-29),(x+w,y+1)],fill=dark)
        draw.line((x+5,y+7,x+5,487),fill=gold,width=2)
        draw.line((x+w-7,y-10,x+w-7,487),fill=mid,width=3)
        for h in range(y+17,483,14):
            draw.line((x+12,h,x+w-12,h),fill=mid,width=2)
    draw.line((1274,154,1274,69),fill=mid,width=3)
    for x,y in ((1039,151),(1156,102),(1362,67),(358,92),(43,76)):
        draw.polygon([(x-7,y),(x-1,y-2),(x,y-9),(x+2,y-2),
                      (x+7,y),(x+2,y+2),(x,y+9),(x-1,y+2)],fill=gold)


def cover(item, path):
    """Render a 2.35:1 JPEG. The complete headline also fits a square thumbnail."""
    from PIL import Image, ImageColor, ImageDraw
    code, _, _, dark, mid = SOURCES[item["source"]]
    gold = "#F0C488"
    image = Image.new("RGB", (1410, 600), dark)
    draw = ImageDraw.Draw(image)
    sky = ImageColor.getrgb(dark)
    haze = ImageColor.getrgb(mid)
    for y in range(504):
        t = 0.58 * (y / 504)**2
        draw.line((0,y,1409,y), fill=tuple(round(a + t * (b-a)) for a,b in zip(sky,haze)))
    _coast(draw, dark, mid, gold)
    label = "节选" if _excerpt(item) else ("研报" if item["kind"] == "report" else "分析")
    draw.text((705,101), f"{BRAND}　·　中东观察", font=_font(28,True), fill=gold, anchor="mm")
    if item.get("historical"):
        label = "往期" + label
    title = _fit(_plain(item["zh_title"]), 35)
    font, lines = _title_lines(title, item.get("title_lines"))
    for n, line in enumerate(lines):
        y = round(264 + (n - (len(lines)-1)/2) * font.size * 1.32)
        draw.text((705,y),line,font=font,fill="#FFF9EB",anchor="mm")
    stamp = f"{code}   /   {label}   /   {item['date'].replace('-', ' . ')}"
    if item.get("sequence"):
        stamp += "   /   " + item["sequence"]
    draw.text((705,436), stamp, font=_font(24), fill="#FFF4D9", anchor="mm")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, format="JPEG", quality=92, subsampling=0)
    return path
