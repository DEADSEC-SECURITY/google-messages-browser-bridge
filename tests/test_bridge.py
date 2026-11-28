from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock

from bridge.api import API
from bridge.browser import direct_recipient, records, same_origin, Unavailable
from bridge.store import Store


class ArchiveTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = Store(Path(temporary.name))

    def test_replay_cursor_and_pairing_lifecycle(self):
        first = self.store.set_ready(True)
        self.assertEqual(self.store.set_ready(True), first)
        self.assertEqual((self.store.archive / "watch-start-ms").read_text(), str(first))
        for _ in range(2):
            self.store.record("c1", "Sample", "+14155550123", False, "last text", [
                ("a", "c1", "Sample", "Hello", 1800000000000, False),
                ("b", "c1", "Sample", "Hi", 1800000000000, True),
            ])
        self.assertEqual([m["MessageID"] for m in self.store.messages("c1", 5, 10 ** 14, "z")], ["b", "a"])
        self.assertEqual([m["MessageID"] for m in self.store.messages("c1", 5, 1800000000000, "b")], ["a"])
        self.assertIsNone(self.store.set_ready(False))
        self.assertFalse((self.store.archive / "watch-start-ms").exists())
        self.assertEqual(self.store.conversations(1)[0]["source_platform"], "sms")

    def test_origin_recipient_and_undated_record(self):
        self.assertTrue(same_origin("https://messages.google.com/web/conversations/13"))
        self.assertFalse(same_origin("https://messages.google.com.example.org/web/conversations/13"))
        self.assertFalse(same_origin("https://messages.google.com@example.org/web/conversations/13"))
        value = {"group": False, "heading": "Human", "explicit_numbers": ["+1 (415) 555-0123"]}
        self.assertEqual(direct_recipient(value), "+14155550123")
        self.assertIsNone(direct_recipient(value | {"group": True}))
        self.assertIsNone(direct_recipient(value | {"explicit_numbers": ["+14155550123", "+14155550124"]}))
        message = {"id": "a", "text": "Sample text", "sender": "", "outgoing": False, "stamp": None}
        self.assertEqual(list(records("c1", value | {"messages": [message]})), [])
        self.assertEqual(list(records("c1", value | {"messages": [message | {"stamp": 123}]}))[0][2], "Human")


class APITest(unittest.IsolatedAsyncioTestCase):
    async def test_mutation_requires_exact_inputs(self):
        browser = AsyncMock()
        api = API(browser)
        payload = {"conversation_id": "abc", "generation": 42, "recipient": "+14155550123", "message": "Hello"}
        status, result = await api.dispatch("POST", "/api/send", payload)
        self.assertEqual((status, result), (200, {"success": True}))
        browser.send.assert_awaited_once_with("abc", 42, "+14155550123", "Hello")
        for invalid in (None, payload | {"recipient": "unverified"}, payload | {"generation": True}):
            with self.assertRaises(ValueError):
                await api.dispatch("POST", "/api/send", invalid)
        self.assertEqual(browser.send.await_count, 1)
        browser.send.side_effect = Unavailable()
        with self.assertRaises(Unavailable):
            await api.dispatch("POST", "/api/send", payload)
