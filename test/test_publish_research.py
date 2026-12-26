import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import research_publish as pub


class Store(dict):
    def put(self, key, value):
        self[key] = copy.deepcopy(value)


class PipelineTests(unittest.TestCase):
    def test_sections_and_reassembly(self):
        sections = pub.sections("a\n\nb\n\nc\n\nd\n\ne", 4)
        self.assertEqual(sections, ["a\n\nb", "c\n\nd", "e"])
        group = [dict(uid="a", segments=3, ordinal=i, zh_text=str(i)) for i in [2, 0, 1]]
        self.assertEqual(pub.combine(group)[0]["zh_text"], "0\n\n1\n\n2")
        with self.assertRaises(ValueError):
            pub.combine(group[:2])
        with self.assertRaises(ValueError):
            pub.combine(group + group[:1])

    def test_cached_pdf_replaces_short_abstract(self):
        raw = b"%PDF-"
        digest = pub.sha(raw.decode())
        store = Store({"pdf/" + digest: "A complete document" * 20})
        pdf = {"raw": pub.base64.b64encode(raw), "sha256": digest}
        item = dict(pdfs=[pdf], text="Short notice", html_status="excerpt")
        pub.read_pdfs(store, item)
        self.assertEqual(item["text_source"], "mineru")
        self.assertTrue(item["text"].startswith("A complete"))
        self.assertNotIn("raw", item["pdfs"][0])

    def test_prepare_preview_receipts_and_next_day(self):
        store = Store()
        item = dict(folder="test", html_status="body", authors=[], date="2026-01-02",
                    title="Archive", url="https://agsi.org/example/", pdfs=[], kind="analysis")
        with tempfile.TemporaryDirectory() as tmp, patch.dict(pub.os.environ, GITHUB_OUTPUT=""):
            root = Path(tmp)
            (root / "test").mkdir()
            (root / "test/article.txt").write_text("Public source text")
            index = {"sources": [dict(source="agsi", items=[item, item])]}
            (root / "index.json").write_text(json.dumps(index))
            pub.prepare(store, "1", root)
            self.assertEqual(store["runs/1/manifest"]["count"], 1)
            data = store["runs/1/source/0"][0]
            data.update(zh_title="测试标题", zh_text="资料整理与解读。")
            store["runs/1/zh/0"] = [data]

            def mock_cover(item, path):
                path.write_bytes(b"\xff\xd8")
                return path

            with patch("scripts.research_layout.cover", mock_cover):
                pub.bundle(store, "1", root / "out")
            self.assertIn("测试标题", (root / "out/index.html").read_text())
            with patch("scripts.research_drafts.deliver", return_value={}) as send:
                with self.assertRaises(ValueError):
                    pub.publish(store, "1")
                article = send.call_args.args[0][0]
                store.put("receipts/" + article["key"] + ".json", {"verified": True})
                pub.publish(store, "1")
            pub.prepare(store, "2", root)
            self.assertEqual(store["runs/2/manifest"], dict(count=0, shards=[]))
