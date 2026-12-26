import json
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from subprocess import CompletedProcess

from scripts import collect_research as app


class CollectionTest(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.today = date(2026, 12, 26)
        self.start = date(2026, 12, 20)

    def collect(self, fetch):
        return app.collect("mei", self.root, self.today, self.start, fetch=fetch)

    def test_live_only_keeps_recent_deduplicated_and_excludes_future(self):
        def get(url):
            slug = url.rstrip("/").split("/")[-1]
            day = {"fresh": 20, "old": 12, "late": 27}[slug]
            return f"<main><h1>Article</h1><time datetime='2026-12-{day}'></time><p>{'content ' * 130}</p></main>".encode()

        urls = ["https://mei.edu/publication/" + name + "/" for name in ("fresh", "fresh", "old", "late")]
        with patch.object(app.research_mei, "discover", return_value=urls):
            result = self.collect(get)
        self.assertEqual(result["outside_window"], 1)
        self.assertEqual(result["errors"], ["future_date"])
        self.assertEqual(len(result["items"]), 1)
        item = result["items"][0]
        self.assertEqual((item["date"], item["html_status"]), ("2026-12-20", "body"))
        self.assertTrue((self.root / item["folder"] / "article.txt").is_file())

    def test_valid_pdf_and_excerpt_save_separately(self):
        def get(url, pdf=False):
            if pdf:
                return b"%PDF-1.7\nfixture\n%%EOF"
            return (b"<h1>Report</h1><div>December 24, 2026</div><div>External Publication</div>"
                    b"<p>Excerpt</p><a href='/wp-content/uploads/2026/12/file.pdf'>Read the PDF</a>")

        def poppler(cmd, **_):
            if cmd[0] == "pdftotext":
                Path(cmd[-1]).write_text("Report text. " * 100)
            return CompletedProcess(cmd, 0, stdout=b"Pages: 3\n")

        with patch.object(app.research_mei, "discover", return_value=["https://mei.edu/report/test/"]), \
                patch.object(app.subprocess, "run", side_effect=poppler):
            result = self.collect(get)
        item = result["items"][0]
        self.assertEqual(item["html_status"], "excerpt")
        pdf, = item["pdfs"]
        self.assertEqual(pdf["pages"], 3)
        self.assertTrue((self.root / item["folder"] / pdf["text"]).exists())
        self.assertFalse((self.root / item["folder"] / "article.txt").exists())

    def test_html_error_and_truncated_pdf_rejected(self):
        for body in (b"<html>Just a moment</html>", b"%PDF-1.7 partial"):
            with self.assertRaises(app.Unavailable):
                app.validate_pdf(body)
        self.assertFalse(app.allowed("https://mei.edu@other.example/file.pdf", app.research_mei.HOSTS))
        self.assertFalse(app.allowed("http://mei.edu/", app.research_mei.HOSTS))
        self.assertFalse(app.allowed("https://mei.edu:1234/", app.research_mei.HOSTS))

    def test_failed_listing_is_not_empty_success(self):
        def blocked(url):
            raise app.Unavailable("http_403")
        result = self.collect(blocked)
        self.assertEqual(result["discovery"], "failed")
        with patch.dict(app.os.environ, {"GITHUB_STEP_SUMMARY": ""}), patch("builtins.print"):
            self.assertFalse(app.write_reports(self.root, [result], self.today, self.start))
        self.assertEqual(json.loads((self.root / "index.json").read_text())["sources"][0]["items"], [])

    def test_outside_window_really_is_empty_success(self):
        with patch.object(app.research_mei, "discover", return_value=["https://mei.edu/publication/older/"]):
            result = self.collect(lambda _: b"<h1>Older</h1><time datetime='2026-11-01'></time>")
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["outside_window"], 1)

    def test_historical_pdf_paths_are_root_relative_and_excluded_from_current_items(self):
        def fake_download(folder, links, fetch):
            (folder / "original-1.pdf").write_bytes(b"fixture")
            return [{"file": "original-1.pdf"}], []

        record = dict(date="2024-10-23", title="An older report", kind="report",
                      authors=[], text="summary", external=True, pdfs=["file"])
        with patch.object(app.research_agsi, "discover", return_value=[app.CONTROLS["agsi"]]), \
                patch.object(app, "parse_page", return_value=record), \
                patch.object(app, "write_pdfs", side_effect=fake_download), \
                patch.dict(app.os.environ, {"GITHUB_STEP_SUMMARY": ""}), patch("builtins.print"):
            result = app.collect("agsi", self.root, self.today, self.start, fetch=lambda _: b"", verify=True)
            self.assertEqual([], result["items"])
            self.assertTrue(app.write_reports(self.root, [result], self.today, self.start))
            relative = result["control"]["folder"] + "/original-1.pdf"
            self.assertTrue(relative.startswith("controls/agsi/"))
            self.assertIn(relative, (self.root / "index.md").read_text())
            (self.root / relative).unlink()
            with self.assertRaisesRegex(app.Unavailable, "broken_archive_reference"):
                app.write_reports(self.root, [result], self.today, self.start)
