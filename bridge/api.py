"""Filesystem-permission protected HTTP interface on a Unix socket."""

import asyncio
import json
import re
from urllib.parse import parse_qs, urlsplit
from .browser import Unavailable
from .store import CURSOR_START, IDENTIFIER, number

CONVERSATION_READ = re.compile(r"/api/conversations/([A-Za-z0-9_.:-]{1,120})/(messages|history)")


class API:
    def __init__(self, browser):
        self.browser = browser
        self.store = browser.store

    async def dispatch(self, method, url, data):
        path = urlsplit(url)
        if path.scheme or path.netloc or path.fragment:
            raise ValueError
        query = parse_qs(path.query, max_num_fields=3)
        if method == "GET":
            if path.path == "/health" and not query:
                return 200, {"status": "ok", "browser_ready": self.browser.ready}
            if path.path == "/pairing" and not query:
                return 200, {"generation": self.store.generation() if self.browser.ready else None}
            limit = int(query.get("limit", ["30"])[0])
            if not 1 <= limit <= 100:
                raise ValueError
            if path.path == "/api/search":
                term = query.get("q", [""])[0]
                if not 1 <= len(term) <= 256:
                    raise ValueError
                return 200, self.store.search(term, limit)
            target = CONVERSATION_READ.fullmatch(path.path)
            if target and target[2] == "history" and not query:
                return 200, self.store.history(target[1])
            if path.path == "/api/conversations" or target and target[2] == "messages":
                before = int(query.get("before", [str(CURSOR_START[0])])[0])
                before_id = query.get("before_id", [CURSOR_START[1]])[0]
                if not 0 <= before <= CURSOR_START[0] or (
                    "before_id" in query and ("before" not in query or not IDENTIFIER.fullmatch(before_id))
                ):
                    raise ValueError
                if target:
                    return 200, self.store.messages(target[1], limit, before, before_id)
                return 200, self.store.conversations(limit, before, before_id)
        if method == "POST" and path.path == "/api/send" and not query:
            if not isinstance(data, dict) or set(data) != {"conversation_id", "generation", "recipient", "message"}:
                raise ValueError
            chat, generation, recipient, message = (
                data[key] for key in ("conversation_id", "generation", "recipient", "message")
            )
            if (not isinstance(chat, str) or not IDENTIFIER.fullmatch(chat) or type(generation) is not int
                    or not isinstance(recipient, str) or number(recipient) != recipient
                    or not isinstance(message, str) or not 1 <= len(message.strip()) <= 2000):
                raise ValueError
            await self.browser.send(chat, generation, recipient, message)
            return 200, {"success": True}
        return 404, {}

    async def serve(self, reader, writer):
        try:
            async with asyncio.timeout(24):
                headers = (await reader.readuntil(b"\r\n\r\n")).decode("ascii").split("\r\n")
                method, url, _ = headers[0].split(" ")
                lengths = [line.partition(":")[2] for line in headers if line.lower().startswith("content-length:")]
                if len(lengths) > 1 or any(line.lower().startswith("transfer-encoding:") for line in headers):
                    raise ValueError
                length = int(lengths[0]) if lengths else 0
                if not 0 <= length <= 12000:
                    raise ValueError
                data = json.loads(await reader.readexactly(length)) if length else None
                status, result = await self.dispatch(method, url, data)
        except (ValueError, UnicodeError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            status, result = 400, {}
        except Unavailable:
            status, result = 409, {}
        except Exception:
            status, result = 503, {}
        output = json.dumps(result, ensure_ascii=False).encode()
        writer.write(f"HTTP/1.1 {status} Result\r\nContent-Type: application/json\r\n"
                     f"Content-Length: {len(output)}\r\nConnection: close\r\n\r\n".encode() + output)
        try:
            await writer.drain()
        finally:
            writer.close()
