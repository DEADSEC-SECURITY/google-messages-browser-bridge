from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from bridge.api import API
from bridge.browser import Browser, direct_recipient, records, same_origin, Unavailable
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

    def test_conversation_pages_keep_ties_and_zero_message_chats(self):
        for chat in ("alpha", "beta", "empty"):
            rows = [] if chat == "empty" else [("one", chat, "Person", "Hi", 5000, False)]
            self.store.record(chat, chat, None, False, "", rows)
        self.assertEqual([row["ConversationID"] for row in self.store.conversations(1)], ["beta"])
        self.assertEqual([row["ConversationID"] for row in self.store.conversations(2, 5000, "beta")],
                         ["alpha", "empty"])
        self.assertEqual(self.store.conversations(2, 0, "empty"), [])

    def test_migrated_direction_is_unknown_until_verified_from_google(self):
        self.store.record("chat", "Fixture", None, False, "", [("msg", "chat", "Fixture", "Hello", 1000, True)])
        with self.store.open() as db:
            db.execute("PRAGMA user_version=0")
        self.store = Store(self.store.state)
        self.assertIsNone(self.store.messages("chat", 1, 4000, "z")[0]["IsFromMe"])
        self.assertEqual(self.store.history("chat")["unknown_direction_messages"], 1)
        for direction in (False, None):
            self.store.record("chat", "Fixture", None, False, "", [("msg", "chat", "Fixture", "Hello", 1000, direction)])
        self.assertEqual(self.store.messages("chat", 1, 4000, "z")[0]["IsFromMe"], 0)
        self.assertIsNone(self.store.history("chat")["web_boundary_checked_ms"])
        self.store.mark_history_boundary("chat")
        self.assertIn("chat", self.store.history_boundaries())
        self.assertEqual(self.store.history("chat")["oldest_ms"], 1000)

    def test_inbox_updates_preserve_existing_metadata_and_deduplicate(self):
        self.store.record("chat", "Known title", "+14155550123", False, "revision", [])
        text = "Exact incoming text with an ending beyond the preview. " * 40
        message = {"id": "incoming", "chat": "chat", "stamp": 9000, "text": text, "sender": "Known sender"}
        for _ in range(2):
            self.store.record_observed("messages", [message])
        self.store.record_observed("conversations", [
            {"chat": "chat", "title": "", "recipient": "", "group": False, "stamp": 7000},
        ])
        with self.store.open() as db:
            self.assertEqual(db.execute("SELECT body,is_from_me FROM messages").fetchall(), [(text, 0)])
            self.assertEqual(db.execute("SELECT heading,participants,revision,updated_ms FROM conversations").fetchall(),
                             [("Known title", '[{"number": "+14155550123"}]', "revision", 9000)])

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


class BrowserRoutesTest(unittest.IsolatedAsyncioTestCase):
    async def test_open_chat_preserves_the_active_google_account_route(self):
        for inbox in ("https://messages.google.com/web/conversations",
                      "https://messages.google.com/web/u/0/conversations",
                      "https://messages.google.com/web/u/2/conversations"):
            with self.subTest(inbox=inbox):
                page = SimpleNamespace(url=inbox + "/", evaluate=AsyncMock(return_value={}))
                async def navigate(url, **options):
                    page.url = url
                page.goto = AsyncMock(side_effect=navigate)
                page.locator = lambda _: SimpleNamespace(wait_for=AsyncMock())
                bridge = Browser(page, None)

                self.assertIsNone(bridge.current_chat())
                await bridge.open_chat("abc")
                self.assertEqual(page.url, inbox + "/abc")
                self.assertEqual(bridge.current_chat(), "abc")
                await bridge.open_chat("abc")
                page.goto.assert_awaited_once()

    async def test_background_scan_returns_to_inbox_without_opening_a_thread(self):
        main_frame = object()
        page = SimpleNamespace(url="https://messages.google.com/web/u/2/conversations/old",
                               main_frame=main_frame, is_closed=lambda: False)
        async def navigate(url, **options):
            page.url = url
        page.goto = AsyncMock(side_effect=navigate)
        page.evaluate = AsyncMock(return_value={"ready": True})
        with TemporaryDirectory() as directory:
            bridge = Browser(page, Store(Path(directory)))
            await bridge.scan()
            await bridge.scan()
            page.goto.assert_awaited_once_with("https://messages.google.com/web/u/2/conversations",
                                               wait_until="commit", timeout=9000)
            self.assertIsNone(bridge.current_chat())
            fixture = {"id": "message", "chat": "chat", "stamp": 1000, "text": "Full text", "sender": ""}
            bridge.receive({"page": page, "frame": object()}, "messages", [fixture])
            self.assertEqual(bridge.store.history("chat")["archived_messages"], 0)
            bridge.receive({"page": page, "frame": main_frame}, "messages", [fixture])
            self.assertEqual(bridge.store.history("chat")["archived_messages"], 1)

    async def test_open_chat_does_not_navigate_away_from_pairing(self):
        for url in ("https://messages.google.com/web/u/0/pair",
                    "https://messages.google.com.example.org/web/u/0/conversations"):
            with self.subTest(url=url):
                page = SimpleNamespace(url=url, goto=AsyncMock())
                bridge = Browser(page, None)
                with self.assertRaises(Unavailable):
                    await bridge.open_chat("abc")
                page.goto.assert_not_awaited()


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
