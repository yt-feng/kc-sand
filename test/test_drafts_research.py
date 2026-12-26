import base64
import copy
import json
import os
import unittest
from unittest.mock import patch

import requests

from scripts import research_drafts as drafts


def article(index):
    return dict(key=f"key{index}", title=f"贸易联系（第{index}篇）", author="旅客马爷爷", digest="摘要",
                content=f"<p>正文 {index} &amp; 译文</p>", content_source_url="https://example.org/test",
                cover_b64=base64.b64encode(b"\xff\xd8jpeg\xff\xd9").decode())


class Store(dict):
    def put(self, key, value):
        self[key] = copy.deepcopy(value)


class Remote:
    """In-memory official account. All parts share one source URL and cover."""
    def __init__(self):
        self.news = {}
        self.actions = []
        self.fail = []
        self.wrong = False
        self.hidden = False
        self.secret = "hidden-value"

    def post(self, url, **kwargs):
        assert url.startswith("https://api.weixin.qq.com/cgi-bin/")
        assert not kwargs["allow_redirects"]
        endpoint = url.partition("cgi-bin/")[2]
        self.actions.append(endpoint)
        data = json.loads(kwargs.get("data", b"{}"))
        if endpoint == "stable_token":
            assert data["secret"] == self.secret
            result = {"access_token": self.secret}
        elif endpoint == "draft/batchget":
            items = [] if self.hidden else [
                {"media_id": mid, "content": {"news_item": news}} for mid, news in self.news.items()]
            result = {"item": items[data["offset"]:data["offset"] + data["count"]], "total_count": len(items)}
        elif endpoint == "material/add_material":
            assert kwargs["files"]["media"][1].startswith(b"\xff\xd8")
            result = {"media_id": "thumb"}
        elif endpoint == "draft/add":
            failure = self.fail.pop(0) if self.fail else None
            if isinstance(failure, int):
                result = {"errcode": failure, "errmsg": self.secret}
            else:
                mid = "draft" + str(len(self.news))
                assert all("cover_b64" not in a and "key" not in a for a in data["articles"])
                self.news[mid] = data["articles"]
                if failure == "timeout":
                    raise requests.Timeout("access_token=" + self.secret)
                result = {"media_id": mid}
        elif endpoint == "draft/get":
            records = copy.deepcopy(self.news[data["media_id"]])
            if self.wrong:
                records[0]["title"] = "同一来源的另一篇"
            result = {"news_item": records}
        else:
            raise AssertionError("unexpected endpoint")
        r = requests.Response()
        r.status_code = 200
        r._content = json.dumps(result, ensure_ascii=False).encode()
        return r


class DraftTest(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.remote = Remote()
        for ctx in (patch.dict(os.environ, SAND_MP_APPID="test", SAND_MP_APPSECRET=self.remote.secret),
                    patch.object(requests.Session, "post", self.remote.post),
                    patch.object(drafts.time, "sleep")):
            ctx.start()
            self.addCleanup(ctx.stop)

    def test_balanced_groups_and_deleted_remote(self):
        data = [article(i) for i in range(25)]
        result = drafts.deliver(data + [article(0)], self.store)
        self.assertEqual(result, dict(total=26, created=25, groups=4, skipped=1, recovered=0))
        self.assertEqual([len(x) for x in self.remote.news.values()], [7, 6, 6, 6])
        self.assertEqual(self.remote.actions.count("draft/get"), 4)
        self.assertEqual(self.remote.actions.count("material/add_material"), 1)
        self.remote.news.clear()
        self.remote.actions.clear()
        self.assertEqual(drafts.deliver(data, self.store)["skipped"], 25)
        self.assertFalse(self.remote.actions)
        self.assertNotIn(self.remote.secret, json.dumps(self.store))

    def test_existing_first_part_only(self):
        drafts.deliver([article(1)], Store())
        result = drafts.deliver([article(1), article(2), article(3)], self.store)
        self.assertEqual(result, dict(total=3, created=2, recovered=1, skipped=0, groups=2))
        self.assertEqual(len(self.remote.news), 3)

    def test_timeout_resolved_without_resubmit(self):
        self.remote.fail = ["timeout"]
        result = drafts.deliver([article(1)], self.store)
        self.assertEqual(result["created"], 1)
        self.assertEqual(self.remote.actions.count("draft/add"), 1)
        self.assertTrue(self.store["receipts/key1.json"]["verified"])

    def test_unknown_add_survives_regrouping(self):
        self.remote.hidden = True
        self.remote.fail = ["timeout"]
        with self.assertRaisesRegex(drafts.DraftError, "add_unconfirmed") as err:
            drafts.deliver([article(i) for i in range(5)], self.store)
        self.assertNotIn(self.remote.secret, str(err.exception))
        self.assertNotIn("receipts/key0.json", self.store)
        with self.assertRaisesRegex(drafts.DraftError, "add_unconfirmed"):
            drafts.deliver([article(1)], self.store)
        self.assertEqual(self.remote.actions.count("draft/add"), 1)
        self.remote.hidden = False
        result = drafts.deliver([article(1), article(2)], self.store)
        self.assertEqual(result["created"], 1)
        self.assertEqual(result["recovered"], 1)
        self.assertTrue(self.store["receipts/key0.json"]["verified"])
        self.assertEqual(len(self.remote.news), 2)

    def test_mismatching_readback_never_marked_success(self):
        self.remote.wrong = True
        with self.assertRaisesRegex(drafts.DraftError, "readback_mismatch"):
            drafts.deliver([article(1)], self.store)
        self.assertNotIn("receipts/key1.json", self.store)
        self.remote.wrong = False
        self.assertEqual(drafts.deliver([article(1)], self.store)["recovered"], 1)
        self.assertEqual(self.remote.actions.count("draft/add"), 1)

    def test_explicit_rejection_and_crop_fallback(self):
        self.remote.fail = [40003, 53401]
        with self.assertRaisesRegex(drafts.DraftError, "40003") as err:
            drafts.deliver([article(1)], self.store)
        self.assertNotIn(self.remote.secret, str(err.exception))
        self.assertEqual(drafts.deliver([article(1)], self.store)["created"], 1)
        self.assertNotIn("pic_crop_1_1", self.remote.news["draft0"][0])

    def test_empty_does_not_contact_api(self):
        self.assertEqual(drafts.deliver([], self.store)["total"], 0)
        self.assertFalse(self.remote.actions)

    def test_lost_receipt_after_verification(self):
        class InterruptedStore(Store):
            def put(self, key, value):
                if key == "receipts/key1.json" and not self.get("interrupted"):
                    self["interrupted"] = True
                    raise OSError("sensitive storage URL")
                super().put(key, value)

        store = InterruptedStore()
        with self.assertRaisesRegex(drafts.DraftError, "delivery_failed"):
            drafts.deliver([article(1)], store)
        self.remote.news.clear()
        self.assertEqual(drafts.deliver([article(1)], store)["recovered"], 1)
        self.assertEqual(self.remote.actions.count("draft/add"), 1)

    def test_deleted_cover_refreshed_once(self):
        self.remote.fail = [40007]
        self.assertEqual(drafts.deliver([article(1)], self.store)["created"], 1)
        self.assertEqual(self.remote.actions.count("material/add_material"), 2)
