import tempfile
import unittest
from pathlib import Path

from bs4 import BeautifulSoup

from scripts.research_layout import BRAND, MAX_CHARS, cover, render


def fixture(**kwargs):
    data = dict(source="mecouncil", kind="analysis", html_status="body", text_source="html",
                title="Trade & Connectivity", zh_title="航行自由与海湾经济安全",
                zh_text="地区贸易与航运相互影响。\n\n### 海湾国家的选择\n\n<研究> & 评述。", authors=["G. Analyst"],
                date="2026-12-23", url="https://mecouncil.org/blog_posts/sample/", pdfs=[])
    return {**data, **kwargs}


class LayoutTest(unittest.TestCase):
    def test_metadata_escaping_and_disclosure(self):
        article, = render(fixture(authors=["Alice & Bob", "<script>"]))
        self.assertEqual(set(article), {"title", "author", "digest", "content", "content_source_url"})
        self.assertEqual(article["author"], BRAND)
        self.assertEqual(article["content_source_url"], fixture()["url"])
        self.assertIn("机器翻译", article["content"])
        self.assertIn("中东全球事务理事会", article["content"])
        self.assertIn("Trade &amp; Connectivity", article["content"])
        self.assertIn("Alice &amp; Bob", article["content"])
        self.assertIn("&lt;研究&gt; &amp; 评述。", article["content"])
        self.assertNotIn("<script>", article["content"])
        self.assertNotIn("###", article["content"])
        self.assertNotIn("节选", article["content"])

    def test_no_false_claim_of_full_text(self):
        record = fixture(html_status="excerpt", source="mei")
        part, = render(record)
        self.assertIn("节选", part["title"])
        self.assertIn("节选", part["content"])
        self.assertIn("节选", part["digest"])
        whole, = render({**record, "text_source": "mineru"})
        self.assertNotIn("节选", whole["title"])

    def test_long_text_is_balanced_and_not_lost(self):
        paragraphs = [f"第{i}段" + "利率、汇率与政府预算。" * 13 for i in range(230)]
        item = fixture(zh_title="沙特阿拉伯与阿联酋的经济发展" * 5, zh_text="\n\n".join(paragraphs))
        for cap in (950000, 18000):
            articles = render(item, max_bytes=cap)
            self.assertGreater(len(articles), 1)
            actual = []
            for n, article in enumerate(articles, 1):
                self.assertLessEqual(len(article["title"]), 35)
                self.assertLessEqual(len(article["digest"]), 100)
                self.assertTrue(article["title"].endswith(f"（{n}/{len(articles)}）"))
                self.assertLessEqual(len(article["content"]), MAX_CHARS)
                self.assertLessEqual(len(article["content"].encode()), cap)
                parsed = BeautifulSoup(article["content"], "html.parser")
                actual.extend(p.get_text() for p in parsed.section.find_all("p", recursive=False))
            self.assertEqual(actual, paragraphs)

    def test_single_huge_unpunctuated_paragraph(self):
        raw = "甲乙丙丁" * 5252
        articles = render(fixture(zh_text=raw))
        self.assertEqual(len(articles), 2)
        self.assertEqual(sum(article["content"].count("甲") for article in articles), raw.count("甲"))

    def test_invalid_input(self):
        for item in (fixture(zh_title=" "), fixture(zh_text=""), fixture(url="javascript:alert(0)")):
            with self.assertRaises(ValueError):
                render(item)

    def test_crop_ready_jpeg(self):
        try:
            from PIL import Image
            from scripts.research_layout import _font
            _font(25)
        except (ImportError, RuntimeError):
            self.skipTest("Cover tests require Pillow and a supported CJK font")
        with tempfile.TemporaryDirectory() as tmp:
            filename = Path(tmp) / "demo.jpg"
            self.assertEqual(cover(fixture(zh_title="中东地区贸易发展" * 7), filename), filename)
            self.assertLess(filename.stat().st_size, 1024 * 1024)
            with Image.open(filename) as image:
                self.assertEqual(image.size, (1410, 600))
                self.assertEqual(image.format, "JPEG")
