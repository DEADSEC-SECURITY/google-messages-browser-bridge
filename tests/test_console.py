import asyncio
import fcntl
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, Mock, patch

from bridge.browser import Unavailable
from bridge.console import Console
from bridge.pairing import Pairing, SessionRequired, destination, validate_event


ORIGIN = "https://messages.example.com"
OWNER = "authentik-owner-id"
IDENTITY = {"x-authentik-uid": OWNER}
POST = {**IDENTITY, "content-type": "application/json", "origin": ORIGIN}


class ConsoleTest(IsolatedAsyncioTestCase):
    def setUp(self):
        self.pairing = Mock(start=AsyncMock(), frame=AsyncMock(), close=AsyncMock())
        self.pairing.status.return_value = {"connected": False, "busy": False}
        self.console = Console(self.pairing, ORIGIN, OWNER)

    async def test_requires_proxy_identity_and_exact_origin(self):
        for identity in ({}, {"x-authentik-uid": "another-user"}):
            for route in ("/", "/status", "/session/frame"):
                status, _, _, _ = await self.console.dispatch("GET", route, identity, b"")
                self.assertEqual(status, 403)
        for origin in ("https://other.example.com", "null", ORIGIN + ".example", ""):
            status, _, _, _ = await self.console.dispatch("POST", "/session", {**POST, "origin": origin}, b"{}")
            self.assertEqual(status, 403)
        self.pairing.start.assert_not_awaited()
        status, _, _, _ = await self.console.dispatch("GET", "/api/search?q=private", IDENTITY, b"")
        self.assertEqual(status, 404)

    async def test_pairing_token_required_for_frames(self):
        token = "A" * 43
        self.pairing.start.return_value = token
        self.pairing.frame.return_value = ("Google Account", b"example-frame", "view")
        status, _, output, _ = await self.console.dispatch("POST", "/session", POST, b"{}")
        self.assertEqual((status, json.loads(output)), (200, {"token": token}))
        with self.assertRaises(SessionRequired):
            await self.console.dispatch("GET", "/session/frame", IDENTITY, b"")
        self.pairing.frame.assert_not_awaited()
        headers = {**IDENTITY, "x-pairing-session": token}
        self.assertEqual(await self.console.dispatch("GET", "/session/frame", headers, b""),
                         (200, "image/jpeg", b"example-frame", "view"))
        self.pairing.frame.assert_awaited_once_with(token)

    async def test_real_socket_returns_no_store(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "ui.sock"
            async with await asyncio.start_unix_server(self.console.serve, path):
                reader, writer = await asyncio.open_unix_connection(path)
                writer.write(f"GET / HTTP/1.1\r\nX-Authentik-Uid: {OWNER}\r\n\r\n".encode())
                output = await reader.read()
                writer.close()
                await writer.wait_closed()
                self.assertIn(b"HTTP/1.1 200", output)
                self.assertIn(b"Cache-Control: private, no-store", output)
                self.assertIn(b"frame-ancestors 'none'", output)
                self.assertIn(b"Phone pairing", output)


class PairingTest(IsolatedAsyncioTestCase):
    async def test_lease_adopts_paired_tab_and_withholds_inbox(self):
        with TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            original = Mock(goto=AsyncMock(), close=AsyncMock())
            page = Mock(is_closed=Mock(return_value=False), goto=AsyncMock(), close=AsyncMock(),
                        screenshot=AsyncMock(return_value=b"sample"), evaluate=AsyncMock())
            page.url = "https://messages.google.com/web/authentication"
            browser = Mock(page=original, lock=asyncio.Lock(), ready=True)
            original.context.new_page = AsyncMock(return_value=page)
            pairing = Pairing(browser, run_dir, (ValueError,))

            with (run_dir / "pair.lock").open("a") as legacy:
                fcntl.flock(legacy, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with self.assertRaises(Unavailable):
                    await pairing.start()

            token = await pairing.start()
            self.assertTrue((run_dir / "pairing.active").is_file())
            self.assertFalse(browser.ready)
            self.assertEqual(original.goto.await_args.args, ("about:blank",))
            with self.assertRaises(SessionRequired):
                await pairing.frame("B" * 43)
            page.evaluate.return_value = {"width": 1360, "height": 900}
            state, screenshot, view = await pairing.frame(token)
            self.assertEqual((state, screenshot), ("Google Messages", b"sample"))
            browser.store.set_ready.assert_called_once_with(False)
            page.keyboard.insert_text = AsyncMock()
            with self.assertRaises(Unavailable):
                await pairing.event(token, "wrong-view", {"type": "text", "text": "sample"})
            await pairing.event(token, view, {"type": "text", "text": "sample"})
            page.keyboard.insert_text.assert_awaited_once_with("sample")
            page.url = "https://messages.google.com/web/u/0/conversations"
            page.evaluate.return_value = {"ready": False}
            self.assertEqual(await pairing.frame(token), ("waiting", None, None))
            page.evaluate.return_value = {"ready": True}
            self.assertEqual(await pairing.frame(token), ("paired", None, None))
            self.assertEqual(page.screenshot.await_count, 1)
            with self.assertRaises(Unavailable):
                await pairing.event(token, view, {"type": "key", "key": "Enter"})
            page.url = "https://accounts.google.com/v3/signin/identifier"
            self.assertEqual(await pairing.frame(token), ("paired", None, None))

            page.url = "https://messages.google.com/web/u/0/conversations"
            await pairing.close(token)
            self.assertFalse((run_dir / "pairing.active").exists())
            self.assertIs(browser.page, page)
            page.close.assert_not_awaited()
            original.close.assert_awaited_once()
            with self.assertRaises(SessionRequired):
                await pairing.frame(token)

            # Expiring an unfinished session restores the original scanner tab.
            browser.page = original
            token = await pairing.start()
            with patch("bridge.pairing.monotonic", return_value=pairing.deadline):
                await pairing.expire()
            self.assertFalse((run_dir / "pairing.active").exists())
            self.assertIs(browser.page, original)
            self.assertEqual(original.goto.await_args.args, ("https://messages.google.com/web/",))
            page.close.assert_awaited_once()


class PairingBoundsTest(TestCase):
    def test_only_expected_google_pairing_destinations(self):
        self.assertEqual(destination("https://messages.google.com/web/authentication"), "Google Messages")
        self.assertEqual(destination("https://accounts.google.com/v3/signin/challenge/pwd"), "Google Account")
        for url in (
            "http://messages.google.com/web/authentication",
            "https://accounts.google.com.example/v3/signin/identifier",
            "https://accounts.google.com/SignOutOptions",
            "https://messages.google.com/web/archived",
            "https://messages.google.com/web/new",
            "https://example.com/",
        ):
            self.assertIsNone(destination(url), url)

    def test_input_is_bounded_and_has_no_browser_commands(self):
        for data in (
            {"type": "navigate", "url": "https://example.com"},
            {"type": "key", "key": "Control+l"},
            {"type": "text", "text": "\x00"},
            {"type": "text", "text": "x" * 1025},
            {"type": "click", "x": float("nan"), "y": 0.5},
            {"type": "scroll", "x": 0.5, "y": 0.5, "delta": 9000},
        ):
            with self.subTest(data=data), self.assertRaises(ValueError):
                validate_event(data)
