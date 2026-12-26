import unittest

from bs4 import BeautifulSoup

from scripts import research_agsi as agsi


URL = "https://agsi.org/analysis/test/"


def article(content, category=""):
    html = f"""
        <section class="analysis-hero"><div class="post-info">{category}
        <p class="post-info__item--date">Dec 9, 2026</p></div>
        <h1>A new paper</h1><a class="author__name">Author A</a>
        <a class="author__name">Author B</a></section>
        <section class="analysis-content">
        <div class="analysis-content__content">{content}
        <p class="analysis-content__disclaimer">Disclaimer</p></div></section>
        <aside><a class="author__name">Author C</a>
        <a href="/wp-content/uploads/old.pdf">Read full paper</a></aside>"""
    return agsi.parse(URL, BeautifulSoup(html, "html.parser"))


class AgsiTests(unittest.TestCase):
    def test_discover_new_shard_filter_and_sort(self):
        pages = {
            "https://agsi.org/sitemap_index.xml": b"""
            <sitemapindex xmlns="urn:test">
              <sitemap><loc>https://agsi.org/analysis-sitemap2.xml</loc></sitemap>
              <sitemap><loc>https://agsi.org/analysis-sitemap.xml</loc></sitemap>
              <sitemap><loc>https://other.example/analysis-sitemap3.xml</loc></sitemap>
            </sitemapindex>""",
            "https://agsi.org/analysis-sitemap2.xml": b"""
            <urlset><url><loc>https://agsi.org/ar/analysis/new/</loc></url>
            <url><loc>https://agsi.org/analysis/new/</loc><lastmod>2026-12-22</lastmod></url>
            </urlset>""",
            "https://agsi.org/analysis-sitemap.xml": b"""
            <urlset><url><loc>https://agsi.org/analysis/test/</loc>
            <lastmod>2026-12-18</lastmod></url></urlset>""",
        }
        self.assertEqual(agsi.discover(pages.__getitem__), ["https://agsi.org/analysis/new/", URL])

        pages["https://agsi.org/media-type/publications/"] = b"""
        <div class="post-card__text-inner"><p class="post-info__item--date">Nov 18, 2026</p>
        <h3 class="post-card__title tax__title"><a href="/analysis/paper/">Report</a></h3>
        </div>"""
        self.assertEqual(agsi.discover(pages.__getitem__, since="2026-12-24"),
                         ["https://agsi.org/analysis/new/", "https://agsi.org/analysis/paper/"])

    def test_listing_fallback(self):
        page = b"""<div class="post-card__text-inner">
        <p class="post-info__item--date">Dec 22, 2026</p>
        <h3 class="analysis__title post-card__title"><a href="/analysis/test/">Test</a></h3></div>"""
        self.assertEqual(agsi.discover({"https://agsi.org/analysis/": page}.__getitem__), [URL])

    def test_missing_content_fails(self):
        with self.assertRaises(ValueError):
            agsi.discover(lambda _: b"<html>Access denied</html>")
        with self.assertRaises(ValueError):
            agsi.parse(URL, BeautifulSoup("<html>No article here</html>", "html.parser"))

    def test_no_related_authors_or_reference_pdfs(self):
        result = article("""
        <h3>Development</h3><p>Text <a href="https://example.org/ref.pdf">PDF</a>.</p>
        <ul><li>One<ul><li>Two</li></ul></li></ul>
        <p><a href="/wp-content/uploads/old.pdf">An earlier study</a></p>""")
        self.assertEqual(result["date"], "2026-12-09")
        self.assertEqual(result["kind"], "analysis")
        self.assertEqual(result["authors"], ["Author A", "Author B"])
        self.assertEqual(result["text"], "Development\n\nText PDF.\n\nOne\n\nTwo\n\nAn earlier study")
        self.assertEqual(result["pdfs"], [])

    def test_publication_online_and_summary_only(self):
        tag = '<a class="publications">Publications</a>'
        online = article("<p>Full article.</p>", tag)
        self.assertEqual(online["kind"], "report")
        self.assertFalse(online["external"])
        pdf = article("""
        <h3>Executive Summary</h3><p>Brief.</p>
        <a href="/wp-content/uploads/2024/10/Paper.pdf">Read the full paper</a>""", tag)
        self.assertEqual(pdf["pdfs"], ["https://agsi.org/wp-content/uploads/2024/10/Paper.pdf"])
        self.assertTrue(pdf["external"])
        self.assertEqual(pdf["text"], "Executive Summary\n\nBrief.")
