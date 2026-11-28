"""Operate only the rendered Google Messages page of a dedicated browser."""

import asyncio
from collections import deque
from pathlib import Path
import os
import re
from urllib.parse import urlsplit

from .store import IDENTIFIER, number

ORIGIN = "https://messages.google.com"
INBOX = ORIGIN + "/web/conversations"
CONVERSATIONS = re.compile(
    r"(?P<base>/web/(?:u/[0-9]+/)?conversations)(?:/(?P<chat>[A-Za-z0-9_.:-]{1,120}))?/?"
)
DOM = Path(__file__).with_name("dom.js").read_text()
UNPAIRED = re.compile(r"/(?:web/(?:u/[0-9]+/)?)?(?:authentication|login|pair|pairing|welcome)(?:/|$)")


class Unavailable(RuntimeError):
    pass


class SendUnconfirmed(RuntimeError):
    pass


def same_origin(url):
    value = urlsplit(url)
    return (value.scheme, value.netloc) == ("https", "messages.google.com")


def direct_recipient(snapshot):
    if snapshot["group"]:
        return None
    numbers = set(filter(None, map(number, [snapshot["heading"], *snapshot["explicit_numbers"]])))
    return next(iter(numbers)) if len(numbers) == 1 else None


def records(chat, snapshot):
    for row in snapshot["messages"]:
        stamp, sender = row["stamp"], row["sender"]
        if IDENTIFIER.fullmatch(row["id"] or "") and row["text"] and stamp and 0 < stamp < 10**14:
            yield (row["id"], chat, (sender or snapshot["heading"] or "Google Messages")[:120],
                   row["text"][:8000], stamp, row["outgoing"])


class Browser:
    def __init__(self, page, store):
        self.page = page
        self.store = store
        self.lock = asyncio.Lock()
        self.ready = False
        self.pending = deque()
        self.polls = 0

    def pairing_window(self):
        return (self.store.state / "run" / "pairing.active").is_file()

    async def snapshot(self):
        if not same_origin(self.page.url):
            return None
        return await self.page.evaluate(DOM)

    def conversation_route(self):
        if same_origin(self.page.url):
            return CONVERSATIONS.fullmatch(urlsplit(self.page.url).path)
        return None

    def current_chat(self):
        route = self.conversation_route()
        return route["chat"] if route else None

    async def open_chat(self, chat):
        if not IDENTIFIER.fullmatch(chat):
            raise ValueError("Invalid conversation ID")
        route = self.conversation_route()
        if route is None:
            raise Unavailable("Google Messages is not displaying its inbox")
        if route["chat"] != chat:
            url = ORIGIN + route["base"] + "/" + chat
            await self.page.goto(url, wait_until="domcontentloaded", timeout=9_000)
        await self.page.locator("mw-conversation-container").wait_for(timeout=7_000)
        if self.current_chat() != chat:
            raise Unavailable("The browser opened a different conversation")
        return await self.snapshot()

    async def older(self, chat, snapshot):
        older = self.page.get_by_role("button", name=re.compile(r"^Load more(?: messages)?$", re.I))
        if await older.count() != 1 or not await older.is_visible():
            return snapshot
        previous = tuple(row["id"] for row in snapshot["messages"])
        await older.click(timeout=2500)
        for _ in range(8):
            await asyncio.sleep(0.35)
            if self.current_chat() != chat:
                raise Unavailable("The conversation changed during history sync")
            snapshot = await self.snapshot()
            if tuple(row["id"] for row in snapshot["messages"]) != previous:
                break
        return snapshot

    def save(self, chat, snapshot, revision):
        self.store.record(chat, snapshot["heading"] or "Google Messages",
                          direct_recipient(snapshot), snapshot["group"], revision,
                          tuple(records(chat, snapshot)))

    async def scan(self):
        if self.lock.locked():
            return
        async with self.lock:
            snapshot = await self.snapshot()
            if not snapshot or not snapshot["ready"]:
                self.ready = False
                url = urlsplit(self.page.url)
                if url.hostname == "accounts.google.com" or same_origin(self.page.url) and UNPAIRED.match(url.path):
                    self.store.set_ready(False)
                return
            self.ready = True
            self.store.set_ready(True)
            if self.pairing_window():
                return
            self.polls += 1
            revisions = self.store.revisions()
            queued = {chat for chat, _ in self.pending}
            for row in snapshot["threads"]:
                chat = row["id"]
                revision = row["label"] + "\n" + row["revision"]
                if chat not in queued and (self.polls % 35 == 0 or revisions.get(chat) != revision):
                    self.pending.append((chat, revision))
                    queued.add(chat)
            current = self.current_chat()
            if current and snapshot["chat_visible"]:
                self.save(current, snapshot, revisions.get(current, ""))
            if not self.pending:
                return
            chat, revision = self.pending.popleft()
            try:
                target = await self.open_chat(chat)
                if not target["messages"] and not target["heading"]:
                    return
                self.save(chat, target, revision)
                if chat not in revisions:
                    for _ in range(15):
                        older = await self.older(chat, target)
                        if [m["id"] for m in older["messages"]] == [m["id"] for m in target["messages"]]:
                            break
                        self.save(chat, older, revision)
                        target = older
            except (Unavailable, ValueError):
                return

    async def send(self, chat, generation, recipient, text):
        if self.lock.locked():
            raise Unavailable("The browser is busy collecting messages")
        async with self.lock:
            if self.pairing_window() or not self.ready or self.store.generation() != generation:
                raise Unavailable("The current pairing is unavailable")
            async with asyncio.timeout(8):
                snapshot = await self.open_chat(chat)
                if direct_recipient(snapshot) != recipient:
                    raise Unavailable("The recipient could not be verified in Google Messages")
                wrapper = self.page.locator("mw-conversation-container")
                composer = wrapper.locator("textarea:visible, [contenteditable=true][role=textbox]:visible")
                if await composer.count() != 1:
                    raise Unavailable("The composer is unavailable")
                occupied = await composer.evaluate("(node) => (node.value ?? node.textContent).trim()")
                if occupied:
                    raise Unavailable("The conversation already has a draft")
                await composer.fill(text, timeout=2_000)
                button = wrapper.get_by_role("button", name=re.compile(r"^Send(?: (?:SMS|RCS|message))?$", re.I))
                if (await button.count() != 1 or not await button.is_enabled()
                        or self.current_chat() != chat or self.store.generation() != generation
                        or direct_recipient(await self.snapshot()) != recipient):
                    if self.current_chat() == chat:
                        await composer.fill("", timeout=2_000)
                    raise Unavailable("The Google Messages send controls did not match")
            before = {item["id"] for item in snapshot["messages"]}
            await button.click(timeout=2500)
            for _ in range(12):
                await asyncio.sleep(0.35)
                result = await self.snapshot()
                if self.current_chat() == chat and result:
                    if any(item["id"] not in before and item["outgoing"] and item["text"] == text
                           for item in result["messages"]):
                        self.save(chat, result, self.store.revisions().get(chat, ""))
                        return
            raise SendUnconfirmed("Inspect the phone before retrying")


async def launch(state):
    executable = os.environ.get("BROWSER_EXECUTABLE", "/usr/bin/chromium")
    return await asyncio.create_subprocess_exec(
        executable, "--no-first-run", "--no-default-browser-check", "--lang=en-US",
        "--disable-sync", "--disable-setuid-sandbox", "--remote-debugging-address=127.0.0.1", "--remote-debugging-port=9222",
        "--password-store=basic", "--user-data-dir=" + str(state / "profile"), INBOX,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=None if os.environ.get("BRIDGE_DEBUG_START") == "1" else asyncio.subprocess.DEVNULL,
    )
