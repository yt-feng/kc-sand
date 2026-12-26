"""Small alignment fixtures, without model loading, inference or remote calls."""
import unittest
from types import SimpleNamespace

from scripts import research_mt as mt


def fixture(translate):
    def batch(inputs, **opts):
        if opts["max_input_length"] != 0:
            raise AssertionError("CTranslate2 must not truncate source units")
        out = []
        for tokens in inputs:
            assert tokens[0] == ">>cmn_Hans<<" and tokens[-1] == "</s>"
            out.append(SimpleNamespace(hypotheses=[list(translate(" ".join(tokens[1:-1])))]))
        return out

    trans = mt.Translator.__new__(mt.Translator)
    trans._source = SimpleNamespace(encode=lambda text, out_type: text.split())
    trans._target = SimpleNamespace(decode_pieces="".join)
    trans._engine = SimpleNamespace(translate_batch=batch)
    trans._simplify = lambda x: x
    trans._memory = {}
    return trans


class TestMT(unittest.TestCase):
    def test_sentence_breaks_quotes_initials_and_decimals(self):
        text = 'Dr. Shah said: “It rose by 5.3%.” Is this true? U.S. exports fell.'
        self.assertEqual(list(mt._sentences(text)),
                         ['Dr. Shah said: “It rose by 5.3%.”', 'Is this true?', 'U.S. exports fell.'])

    def test_aligned_empty_paragraphs_links_labels_and_memoization(self):
        calls = []

        def convert(x):
            calls.append(x)
            return {"One.": "第一。", "Two.": "第二。"}[x]

        t = fixture(convert)
        src = ["", "One. Two.\n\nOne.", "Summary", "[12]", "2026", "https://mei.edu/a/", "原文"]
        self.assertEqual(t.translate(src), ["", "第一。第二。\n\n第一。", "摘要", *src[3:]])
        self.assertEqual(t.translate(["Two."]), ["第二。"])
        self.assertEqual(calls, ["One.", "Two."])
        self.assertEqual(t.translate([]), [])

    def test_expand_and_normalize(self):
        seen = []

        def convert(x):
            seen.append(x)
            return "阿拉伯联合酋长国, 海湾合作委员会: 1,234.56."

        self.assertEqual(fixture(convert).translate(["UAE, GCC."]), ["阿联酋，海合会：1,234.56。"])
        self.assertEqual(seen, ["United Arab Emirates, Gulf Cooperation Council."])

    def test_long_source_units_never_truncated(self):
        words = ["word" + str(n) for n in range(540)]
        pieces = list(fixture(str)._units(" ".join(words)))
        self.assertGreater(len(pieces), 1)
        self.assertEqual(" ".join(part[0] for part in pieces), " ".join(words))
        self.assertTrue(all(len(tokens) <= mt._MAX_TOKENS + 2 for _, tokens in pieces))

    def test_retry_short_translation_in_order(self):
        def convert(x):
            if len(x.split()) > 20:
                return ""
            return "甲" if "first" in x else "乙"

        source = "first " + "alpha " * 15 + "beta " * 15 + "last"
        self.assertEqual(fixture(convert).translate([source]), ["甲乙"])

    def test_never_publish_a_silently_empty_translation(self):
        with self.assertRaises(ValueError):
            fixture(lambda x: "").translate(["Failed."])


if __name__ == "__main__":
    unittest.main()
