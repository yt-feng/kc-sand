"""Offline MinerU fixtures. No live provider calls, secrets or model loads."""
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

from scripts import research_mineru as mineru


RESULT = "https://cdn-mineru.openxlab.org.cn/file.zip?signature=private"


def archive(**files):
    blob = io.BytesIO()
    with zipfile.ZipFile(blob, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    return blob


class MinerUTest(unittest.TestCase):
    def test_plain_paragraphs_links_and_tables(self):
        text = """# **Energy report**
The [market](https://example.org/market_(2026)) changed
in 2026.

![](images/1.png)
<img src="https://example.org/image.jpg">

<table><tr><th>Region</th><th>2025</th><th>2026</th></tr>
<tr><td>Oil &amp; Gas</td><td><b>1,405</b></td><td>−2.1%</td></tr></table>
| Area | Output |
|:---|---:|
| Oman | 42.75 |

Source: <a href="https://example.org">Ministry</a> www.example.org/reports
https://example.org/reports/production
"""
        self.assertEqual(mineru._clean(text).split("\n\n"), [
            "Energy report", "The market changed in 2026.", "Region | 2025 | 2026",
            "Oil & Gas | 1,405 | −2.1%", "Area | Output", "Oman | 42.75", "Source: Ministry",
        ])

    def test_read_only_full_markdown(self):
        files = {"copy.md": "Ignore", "doc/full.md": "\ufeff# Title", "doc/images/1.png": b"data"}
        self.assertEqual(mineru._read_result(archive(**files)), "Title")
        for files in ({"a.md": "A", "b.md": "B"}, {"full.md": "![](a.png)"}, {"meta.json": "{}"}):
            with self.assertRaises(ValueError):
                mineru._read_result(archive(**files))

    @patch("scripts.research_mineru.requests.get")
    def test_refuse_redirects_and_keep_signed_urls_out_of_errors(self, get):
        with self.assertRaises(ValueError):
            mineru._download("https://mineru.net.evil.example/file.zip")
        get.assert_not_called()
        response = get.return_value.__enter__.return_value
        response.status_code = 302
        with self.assertRaisesRegex(RuntimeError, "HTTP 302"):
            mineru._download(RESULT)
        self.assertFalse(get.call_args.kwargs["allow_redirects"])
        get.side_effect = mineru.requests.RequestException(RESULT)
        with self.assertRaises(RuntimeError) as caught:
            mineru._download(RESULT)
        self.assertNotIn("private", str(caught.exception))

    @patch("scripts.research_mineru._download")
    def test_never_download_an_incomplete_task(self, download):
        fake = Mock()
        fake.from_environment.return_value.run.return_value = [], {"ready_for_generation": False, "pending": 1}
        env = {"MINER_U_3": "test", "RPT_SCRIPTS": "test"}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, env, clear=True), \
                patch.dict(sys.modules, mineru_task_ledger=fake), patch.object(sys, "path", sys.path[:]):
            pdf = Path(tmp) / "report.pdf"
            pdf.write_bytes(b"%PDF-1.4 test")
            with self.assertRaisesRegex(RuntimeError, "pending"):
                mineru.extract(pdf)
        self.assertEqual(fake.from_environment.call_args.args[-1], [("MINER_U_3", "test")])
        self.assertEqual(fake.from_environment.return_value.run.call_count, 1)
        download.assert_not_called()

    @unittest.skipUnless(os.getenv("RPT_SCRIPTS"), "shared ledger checkout not available")
    @patch("scripts.research_mineru.requests.get")
    @patch("scripts.research_mineru.requests.Session.request")
    def test_renamed_pdf_reuses_accepted_task_offline(self, request, get):
        # Exercise the actual shared ledger on its local test backend.
        submitted = []

        def provider(method, url, **kw):
            self.assertFalse(kw["allow_redirects"])
            if method == "POST":
                submitted.append(kw["json"]["files"][0]["data_id"])
                data = {"batch_id": "one", "file_urls": ["https://upload.invalid/file"]}
            elif method == "PUT":
                return Mock(status_code=200)
            else:
                data = {"extract_result": [{"data_id": submitted[0], "state": "done", "full_zip_url": RESULT}]}
            reply = Mock(status_code=200)
            reply.json.return_value = {"code": 0, "data": data}
            return reply

        request.side_effect = provider
        response = get.return_value.__enter__.return_value
        response.status_code = 200
        response.iter_content.return_value = [archive(**{"full.md": "# Report"}).getvalue()]
        env = {"RPT_SCRIPTS": os.environ["RPT_SCRIPTS"], "MINER_U": "test",
               "MINERU_LEDGER_BACKEND": "local", "MINERU_CHECKPOINT_SCOPE": "kc-sand-research"}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, env, clear=True), \
                patch.object(sys, "path", sys.path[:]):
            for name in ("download.pdf", "renamed.pdf"):
                pdf = Path(tmp) / name
                pdf.write_bytes(b"%PDF-1.4 test")
                self.assertEqual(mineru.extract(pdf), "Report")
        self.assertEqual(len(submitted), 1)


if __name__ == "__main__":
    unittest.main()
