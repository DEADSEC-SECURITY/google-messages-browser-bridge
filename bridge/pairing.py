"""Time-limited interaction with Google's own pairing pages."""

import asyncio
from contextlib import suppress
import fcntl
import hmac
import math
import re
import secrets
from time import monotonic
from urllib.parse import urlsplit

from .browser import CONVERSATIONS, DOM, ORIGIN, UNPAIRED, Unavailable


PAIR_URL = ORIGIN + "/web/"
LEASE_SECONDS = 15 * 60
GOOGLE_LOGIN_PATH = re.compile(r"/(?:v[0-9]+/)?(?:signin|ServiceLogin|AccountChooser|InteractiveLogin|CheckCookie)(?:/|$)", re.I)
MESSAGES_LOGIN_PATH = re.compile(
    r"/web(?:/u/[0-9]+)?(?:/(?:authentication|login|onboarding|pair|pairing|welcome)(?:/[^/]*)?|/?)"
)
KEYS = {
    "Enter", "Tab", "Shift+Tab", "Escape", "Backspace", "Delete", "Home", "End",
    "ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "PageUp", "PageDown", "Control+a",
}


class SessionRequired(Unavailable):
    pass


def destination(url):
    parts = urlsplit(url)
    if parts.scheme != "https":
        return None
    if parts.netloc == "accounts.google.com" and GOOGLE_LOGIN_PATH.match(parts.path):
        return "Google Account"
    if parts.netloc == "messages.google.com":
        if CONVERSATIONS.fullmatch(parts.path):
            return "inbox"
        if MESSAGES_LOGIN_PATH.fullmatch(parts.path):
            return "Google Messages"
    return None


def bounded(value, low, high):
    return type(value) in (int, float) and low <= value <= high and math.isfinite(value)


def validate_event(data):
    if not isinstance(data, dict):
        raise ValueError
    kind = data.get("type")
    fields = set(data)
    if kind in ("click", "scroll"):
        expected = {"type", "x", "y"} if kind == "click" else {"type", "x", "y", "delta"}
        if (fields != expected or not bounded(data["x"], 0, 1) or not bounded(data["y"], 0, 1)
                or kind == "scroll" and not bounded(data["delta"], -1800, 1800)):
            raise ValueError
    elif kind == "key":
        if fields != {"type", "key"} or not isinstance(data["key"], str) or data["key"] not in KEYS:
            raise ValueError
    elif kind == "text":
        value = data.get("text")
        if (fields != {"type", "text"} or not isinstance(value, str)
                or not 1 <= len(value) <= 1024 or any(ord(char) < 32 or ord(char) == 127 for char in value)):
            raise ValueError
        value.encode()
    else:
        raise ValueError
    return kind


class Pairing:
    def __init__(self, browser, run_dir, browser_errors):
        self.browser = browser
        self.run_dir = run_dir
        self.browser_errors = browser_errors
        self.lock = asyncio.Lock()
        self.token = None
        self.deadline = 0
        self.lease = None
        self.pages = []
        self.watches = {}
        self.viewport = None
        self.view_id = None
        self.paired_page = None
        self.confirmed_unpaired = False

    def status(self):
        return {
            "connected": self.browser.ready,
            "busy": self.browser.pairing_window(),
        }

    async def start(self):
        async with self.lock:
            if self.token or self.browser.lock.locked():
                raise Unavailable
            lease = (self.run_dir / "pair.lock").open("a")
            try:
                fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                lease.close()
                raise Unavailable from None
            self.lease = lease
            try:
                async with self.browser.lock:
                    (self.run_dir / "pairing.active").touch(exist_ok=True)
                    self.browser.ready = False
                    # Pairing in a second tab avoids the bridge competing with the sign-in page.
                    await self.browser.page.goto("about:blank", timeout=3500)
                    page = await self.browser.page.context.new_page()
                    self.pages.append(page)
                    self.watch_page(page)
                    await page.goto(PAIR_URL, wait_until="commit", timeout=12_000)
                    self.token = secrets.token_urlsafe(32)
                    self.deadline = monotonic() + LEASE_SECONDS
            except BaseException:
                await self.finish()
                raise
            return self.token

    def watch_popup(self, page):
        self.pages.append(page)
        self.watch_page(page)

    def watch_page(self, page):
        page.on("popup", self.watch_popup)

        def navigated(frame):
            if frame == page.main_frame and self.viewport and self.viewport[0] == page:
                self.viewport = None

        page.on("framenavigated", navigated)
        self.watches[page] = navigated

    def authorize(self, token):
        if not self.token or not hmac.compare_digest(self.token, token) or monotonic() >= self.deadline:
            raise SessionRequired

    async def target(self):
        page = next((page for page in reversed(self.pages) if not page.is_closed()), None)
        if not page:
            raise SessionRequired
        site = destination(page.url)
        if not self.confirmed_unpaired and (
            site == "Google Account" or site == "Google Messages" and UNPAIRED.match(urlsplit(page.url).path)
        ):
            self.browser.store.set_ready(False)
            self.confirmed_unpaired = True
        if site == "inbox":
            self.viewport = None
            # Verify the rendered inbox while keeping its contents out of console responses.
            snapshot = await page.evaluate(DOM)
            if destination(page.url) == "inbox" and snapshot["ready"]:
                self.paired_page = page
            return page, None
        return page, None if self.paired_page else site

    async def frame(self, token):
        async with self.lock:
            self.authorize(token)
            page, site = await self.target()
            if self.paired_page:
                return "paired", None, None
            if not site:
                return "waiting", None, None
            url = page.url
            viewport = await page.evaluate("({width: innerWidth, height: innerHeight})")
            image = await page.screenshot(type="jpeg", quality=66, scale="css", timeout=3000)
            if page.url != url:
                self.viewport = None
                return "waiting", None, None
            geometry = (page, url, viewport)
            if self.viewport != geometry:
                self.view_id = secrets.token_urlsafe(12)
            self.viewport = geometry
            return site, image, self.view_id

    async def event(self, token, view_id, data):
        kind = validate_event(data)
        async with self.lock:
            self.authorize(token)
            page, site = await self.target()
            if (not site or not self.viewport or view_id != self.view_id
                    or self.viewport[:2] != (page, page.url)):
                raise Unavailable
            if kind in ("click", "scroll"):
                viewport = self.viewport[2]
                width, height = viewport["width"], viewport["height"]
                await page.mouse.move(data["x"] * (width - 1), data["y"] * (height - 1))
                if page.url != self.viewport[1]:
                    raise Unavailable
                if kind == "click":
                    await page.mouse.down()
                    await page.mouse.up()
                else:
                    await page.mouse.wheel(0, data["delta"])
            elif kind == "key":
                await page.keyboard.press(data["key"])
            else:
                await page.keyboard.insert_text(data["text"])

    async def close(self, token):
        async with self.lock:
            self.authorize(token)
            await self.finish()

    async def expire(self):
        async with self.lock:
            if self.token and monotonic() >= self.deadline:
                await self.finish()

    async def shutdown(self):
        async with self.lock:
            await self.finish()

    async def finish(self):
        if not self.lease:
            return
        try:
            async with self.browser.lock:
                original = self.browser.page
                paired = self.paired_page
                for page, navigated in self.watches.items():
                    page.remove_listener("popup", self.watch_popup)
                    page.remove_listener("framenavigated", navigated)
                if paired and not paired.is_closed() and destination(paired.url) == "inbox":
                    self.browser.page = paired
                    self.pages.append(original)
                for page in reversed(self.pages):
                    if page != self.browser.page:
                        with suppress(*self.browser_errors):
                            await page.close(run_before_unload=False)
                if self.browser.page == original:
                    with suppress(*self.browser_errors):
                        await original.goto(PAIR_URL, wait_until="commit", timeout=7500)
        finally:
            self.pages.clear()
            self.watches.clear()
            self.token = None
            self.viewport = None
            self.view_id = None
            self.paired_page = None
            self.confirmed_unpaired = False
            try:
                (self.run_dir / "pairing.active").unlink(missing_ok=True)
            finally:
                self.lease.close()
                self.lease = None
