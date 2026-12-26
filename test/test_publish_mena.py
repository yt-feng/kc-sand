from unittest import TestCase
from scripts.publish_mena import publish

BATCH = b'{"generatedAt":"2026-12-26T00:00:00Z"}'
STORED = {"ok": True, "total": 100, "english": 75, "generatedAt": "2026-12-26T00:00:00.000Z"}


class SyncTests(TestCase):
    def test_readback_after_lost_write_response(self):
        calls = []
        def send(token, body=None):
            calls.append(body)
            if body:
                raise TimeoutError()
            return STORED
        self.assertEqual(publish(BATCH, "fixture", send, lambda _: None), STORED)
        self.assertEqual(calls, [BATCH, None])

    def test_readback_after_ack(self):
        calls = []
        def send(token, body=None):
            calls.append(body)
            return STORED
        self.assertEqual(publish(BATCH, "fixture", send, lambda _: None), STORED)
        self.assertEqual(calls, [BATCH, None])

    def test_never_retry_over_a_later_import(self):
        calls = []
        def send(token, body=None):
            calls.append(body)
            return {**STORED, "generatedAt": "2026-12-27T00:00:00Z"}
        with self.assertRaises(ValueError):
            publish(BATCH, "fixture", send, lambda _: None)
        self.assertEqual(calls, [BATCH, None])
