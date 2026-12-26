"""Offline fixtures for the English Council publication and Afkār templates."""

import json
import unittest

from bs4 import BeautifulSoup

from scripts import research_mec as mec


ARTICLE = "https://mecouncil.org/blog_posts/sample/"
REPORT = "https://mecouncil.org/publication/paper/"


def parse(url, markup):
    return mec.parse(url, BeautifulSoup(markup, "html.parser"))


class CouncilTests(unittest.TestCase):
    def test_discovery_filters_and_keeps_latest_from_both_sections(self):
        def fetch(url):
            if "blog_posts" in url:
                items = [("2026-10-01", ARTICLE.replace("sample", "old")), ("2026-10-02", ARTICLE),
                         ("2026-10-03", "https://mecouncil.org/ar/blog_posts/sample/"),
                         ("2026-10-04", "https://outside.test/blog_posts/sample/")]
            else:
                items = [("2026-10-01", REPORT), ("2026-09-27", REPORT.replace("paper", "old"))]
            return json.dumps([{"date": date, "link": link} for date, link in items]).encode()

        self.assertEqual(mec.discover(fetch, since="2026-10-02"), [ARTICLE, REPORT])

    def test_sitemap_fallback_ranks_valid_pages(self):
        def fetch(url):
            if "wp-json" in url:
                return b"<html>Not available</html>"
            link, date = ((ARTICLE, "2026-02-10") if "blog_posts" in url
                          else (REPORT, "2026-02-12"))
            return f"""<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
              <url><loc>{link}</loc><lastmod>{date}</lastmod></url>
              <url><loc>https://mecouncil.org/ar/publication/other/</loc></url>
            </urlset>""".encode()

        self.assertEqual(mec.discover(fetch), [REPORT, ARTICLE])

    def test_report_original_pdf_not_references_or_related_papers(self):
        paper = parse(REPORT, """
          <meta property="og:title" content="Title and subtitle">
          <script type="application/ld+json">{"datePublished":"2026-07-01"}</script>
          <h1>Title</h1><h1>and subtitle</h1>
          <div class="publication-author-list"><h5 class="name"><a>A. B.</a></h5>
          <h5 class="name">C. D.</h5></div>
          <div class="download-section"><span class="date">July 14, 2026</span>
            <a href="/wp-content/uploads/paper.pdf#page=1">Download</a>
            <a href="//mecouncil.org/wp-content/uploads/paper.pdf">Duplicate</a>
            <a href="https://outside.test/other.pdf">Another host</a></div>
          <div class="text publication-content"><p><h3>Key messages</h3>
            <p>One <b>message</b>.</p><p>Second message.</p>
            <h6><a href="/wp-content/uploads/reference.pdf">Note</a></h6></p></div>
          <h3>More papers</h3>""")
        self.assertEqual(paper["pdfs"], ["https://mecouncil.org/wp-content/uploads/paper.pdf"])
        self.assertEqual(paper["date"], "2026-07-14")
        self.assertEqual(paper["authors"], ["A. B.", "C. D."])
        self.assertEqual(paper["title"], "Title and subtitle")
        self.assertEqual(paper["text"], "Key messages\n\nOne message.\n\nSecond message.\n\nNote")
        self.assertEqual(paper["kind"], "report")

    def test_afkar_uses_original_date_and_excludes_related_authors(self):
        story = parse(ARTICLE, """
          <script type="application/ld+json">{"@graph":[{"dateModified":"2026-09-20",
             "datePublished":"2026-09-01T05:12:00Z"}]}</script>
          <h1>Markets</h1><h6 class="authors pt-serifregular"><a>A</a>, <a>B</a></h6>
          <div id="blog-content-wp"><div class="text"><p><p>Article text.</p></p></div>
          <div class="text content-issue-country">Topic</div></div>
          <h6 class="authors">Other author</h6>""")
        self.assertEqual(story, {"date": "2026-09-01", "title": "Markets", "authors": ["A", "B"],
                                 "kind": "analysis", "text": "Article text.", "pdfs": []})

    def test_unknown_markup_is_not_article_text(self):
        with self.assertRaises(ValueError):
            parse(ARTICLE, "<h1>Please wait</h1><p>Not an article</p>")
