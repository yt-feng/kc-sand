"""Offline Hy-MT2 tests. No model, subprocess, listener or external calls."""
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from scripts import research_hy as hy


def fixture():
    engine = hy.Translator.__new__(hy.Translator)
    engine._base = "http://127.0.0.1:12345"
    return engine


class TestHyMT(unittest.TestCase):
    def test_guard_precedes_even_downloading(self):
        with patch.dict(hy.os.environ, {"GITHUB_ACTIONS": "false"}), patch.object(hy, "_artifact") as fetch:
            with self.assertRaisesRegex(RuntimeError, "GitHub-hosted"):
                hy.Translator()
            fetch.assert_not_called()

    def test_cache_verification_and_replacement(self):
        content = b"small test data"
        sha = hashlib.sha256(content).hexdigest()
        with tempfile.TemporaryDirectory() as path, patch.object(hy, "CACHE", Path(path)), \
                patch.object(hy.requests, "get") as fetch:
            url = "https://example.invalid/test.bin"
            (Path(path) / "test.bin").write_bytes(b"bad cache")
            fetch.return_value.__enter__.return_value.iter_content.return_value = [content]
            self.assertEqual(hy._artifact(url, sha).read_bytes(), content)
            self.assertEqual(hy._artifact(url, sha).read_bytes(), content)
            self.assertEqual(fetch.call_count, 1)

    def test_prompt_and_clean(self):
        plain = "将以下文本翻译为简体中文，注意只需要输出翻译后的结果，不要额外解释：\n\n"
        self.assertEqual(hy._prompt("A report"), plain + "A report")
        self.assertEqual(hy._prompt("The GCC"), "参考下面的翻译：\nGCC 翻译成 海合会\n" + plain + "The GCC")
        self.assertEqual(hy._clean("The GCC", "<think>x</think>\n译文：“海合会”"), "海合会")
        for output in ["", "<think>unfinished", "A report on oil.", "海合会的成员" * 7]:
            with self.assertRaises(ValueError):
                hy._clean("A report on oil.", output)

    def test_long_inputs_preserved(self):
        source = " ".join(f"Report {i}. Some words here!" for i in range(400)) + "海" * 610
        parts = list(hy._pieces(source))
        self.assertEqual("".join(parts), source)
        self.assertGreater(len(parts), 2)
        self.assertTrue(all(len(part.encode()) <= 1200 for part in parts))

    def test_order_paragraphs_and_dedup(self):
        engine = fixture()
        values = ["One", "", "One\r\nTwo\n\n2026", "中文原文", "https://example.org/"]
        engine._request = Mock(side_effect=lambda s, seed: {"One": "一", "Two": "二"}[s])
        self.assertEqual(engine.translate(values), ["一", "", "一\r\n二\n\n2026", *values[3:]])
        self.assertEqual(engine._request.call_count, 2)
        self.assertEqual(engine.translate([]), [])

    def test_clipped_generation_fails_closed_without_document_text(self):
        with patch.object(hy.requests, "post") as post:
            post.return_value.json.return_value = {
                "choices": [{"finish_reason": "length", "message": {"content": "测试"}}]
            }
            with self.assertRaisesRegex(RuntimeError, "completeness") as err:
                fixture().translate(["confidential input"])
            self.assertNotIn("confidential", str(err.exception))
            self.assertEqual(post.call_count, 2)
            self.assertEqual(post.call_args.args[0], "http://127.0.0.1:12345/v1/chat/completions")
            self.assertEqual(post.call_args.kwargs["json"]["messages"],
                             [{"role": "user", "content": hy._prompt("confidential input")}])

    def test_retry_then_resegment_when_necessary(self):
        engine = fixture()
        def request(src, seed):
            if len(src) > 150:
                raise ValueError("truncated")
            return "左" if "left" in src else "右"
        engine._request = request
        self.assertEqual(engine.translate(["left " * 20 + "right " * 20]), ["左右"])

    def test_http_error_does_not_log_body(self):
        with patch.object(hy.requests, "post", side_effect=hy.requests.RequestException("private input")):
            with self.assertRaisesRegex(RuntimeError, "inference failed") as err:
                fixture().translate(["private input"])
            self.assertNotIn("private input", str(err.exception))


if __name__ == "__main__":
    unittest.main()
