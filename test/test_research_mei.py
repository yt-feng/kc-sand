import unittest

from bs4 import BeautifulSoup

from scripts import research_mei as mei


def parse(html, slug="publication/a/"):
    return mei.parse(mei.BASE + slug, BeautifulSoup(html, "html.parser"))


class MEITest(unittest.TestCase):
    def test_combine_cards_keep_most_recent_and_exclude_other_languages(self):
        pages = {
            "research-commentary/": """
                <div><a href="/publication/a/?utm_source=x">A</a> December 21, 2026</div>
                <div><a href="/policymemo/c/">C</a> December 18, 2026</div>
                <div><a href="/podcast/p/">P</a> December 20, 2026</div>
                <a href="/ar/publication/a/">Translated</a><a href="https://example.org/report/other/">Other</a>
            """,
            "reports/": """
                <div><a href="/report/d/">D</a> December 14, 2026</div>
                <div><a href="/report/old/">Old</a> August 5, 2025</div>
            """,
            "research-commentary-publications/": """
                <div><a href="https://www.mei.edu/publication/a">A</a> December 21, 2026</div>
                <div><a href="/publication/old/">Old</a> November 20, 2026</div>
            """,
        }

        def fetch(url):
            return pages.get(url.removeprefix(mei.BASE), "<sitemapindex/>").encode()

        self.assertEqual(mei.discover(fetch, "2026-12-18"),
                         [mei.BASE + s for s in ("publication/a/", "policymemo/c/", "report/d/")])
        self.assertEqual(mei.discover(fetch, "2027-01-01"),
                         [mei.BASE + "publication/a/", mei.BASE + "report/d/"])

    def test_sitemap_fallback_uses_last_shard(self):
        def fetch(url):
            if url == mei.BASE + "sitemap_index.xml":
                return b"""<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
                    <sitemap><loc>https://mei.edu/research-sitemap.xml</loc></sitemap>
                    <sitemap><loc>https://mei.edu/research-sitemap10.xml</loc></sitemap>
                    <sitemap><loc>https://other.example/report-sitemap.xml</loc></sitemap></sitemapindex>"""
            if url == mei.BASE + "research-sitemap10.xml":
                return b"""<urlset><url><loc>https://mei.edu/publication/new/</loc>
                           <lastmod>2026-12-22T18:19:00Z</lastmod></url></urlset>"""
            if url.endswith("xml"):
                self.fail(url)
            raise OSError("HTTP 403")

        self.assertEqual(mei.discover(fetch), [mei.BASE + "publication/new/"])
        with self.assertRaises(ValueError):
            mei.discover(lambda _: b"<html>Just a moment</html>")

    def test_native_report_and_original_download(self):
        result = parse("""
            <nav><a href="/person/other/">Staff</a></nav>
            <main><h1>Report</h1><div>December 14, 2026</div>
            <p><a href="/person/a/">First</a>, <a href="/person/b/">Second</a></p>
            <menu class="social-anchor-group__items">
              <li>X</li><li>Facebook</li><li>LinkedIn</li><li>Email</li><li>Print</li>
            </menu>
            <p>Introduction with <em>italics</em> and context.</p>
            <p><a href="#top">Back to top</a></p>
            <p><a href="/wp-content/uploads/2026/12/report.pdf#page=1">Read as PDF</a></p>
            <a href="/wp-content/uploads/2026/12/report.pdf">Read the PDF</a>
            <a href="https://other.example/report.pdf">Download PDF</a>
            <h3>Summary</h3><ol><li>Evidence</li><li>Implications</li></ol>
            <p>A <a href="/wp-content/uploads/old.pdf">previous study</a> of trade.</p>
            <h3>More Like This</h3><p>Unrelated story.</p></main>""", "report/a/")
        self.assertEqual(result["authors"], ["First", "Second"])
        self.assertEqual(result["date"], "2026-12-14")
        self.assertEqual(result["kind"], "report")
        self.assertFalse(result["external"])
        self.assertEqual(result["pdfs"], [mei.BASE + "wp-content/uploads/2026/12/report.pdf"])
        self.assertEqual(result["text"], "Introduction with italics and context.\n\nSummary\n\n"
                         "Evidence\n\nImplications\n\nA previous study of trade.")

    def test_external_not_full_text(self):
        result = parse("""<h1>Comment</h1><div>External Publication</div>
            <div>December 21, 2026</div><a href="/person/writer/">Writer</a>
            <p>Preview only.</p><a href="https://other.example/essay/?utm_source=mei">Read More in Outlet</a>
            <p>The Middle East Institute (MEI) is an independent, non-partisan institution.</p>
            <p>Donor details.</p>
            <h3>More Like This</h3><p>Something else</p>""")
        self.assertTrue(result["external"])
        self.assertEqual(result["external_url"], "https://other.example/essay/")
        self.assertEqual(result["text"], "Preview only.")
        self.assertEqual(result["authors"], ["Writer"])
        self.assertEqual(result["kind"], "analysis")
        with self.assertRaises(ValueError):
            parse("<title>Just a moment</title>")


if __name__ == "__main__":
    unittest.main()
