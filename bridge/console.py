"""Private HTTP socket for the optional browser pairing console."""

import asyncio
import hmac
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

from .browser import Unavailable
from .pairing import SessionRequired


ASSETS = Path(__file__).with_name("console")
STATIC = {
    "/": ("text/html; charset=utf-8", "index.html"),
    "/console.css": ("text/css; charset=utf-8", "console.css"),
    "/console.js": ("text/javascript; charset=utf-8", "console.js"),
}
REASONS = {200: "OK", 400: "Bad Request", 403: "Forbidden", 404: "Not Found",
           409: "Conflict", 410: "Gone", 503: "Service Unavailable"}
HEADER = re.compile(r"[A-Za-z0-9-]+")
OWNER_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
VIEW = re.compile(r"[A-Za-z0-9_-]{16}")


def secure_origin(origin):
    parts = urlsplit(origin)
    if (parts.scheme != "https" or not parts.hostname or parts.username is not None
            or origin != f"https://{parts.netloc}"):
        raise ValueError("BRIDGE_UI_ORIGIN must be a bare HTTPS origin")
    return origin


class Console:
    def __init__(self, pairing, origin, owner):
        if not OWNER_ID.fullmatch(owner):
            raise ValueError("BRIDGE_UI_OWNER_UID must be a valid Authentik user identifier")
        self.owner = owner
        self.pairing = pairing
        self.origin = secure_origin(origin)
        self.assets = {path: (mime, (ASSETS / name).read_bytes()) for path, (mime, name) in STATIC.items()}

    async def dispatch(self, method, path, headers, body):
        if not hmac.compare_digest(headers.get("x-authentik-uid", ""), self.owner):
            return self.result(403, {"error": "owner_required"})
        if method == "GET" and path in self.assets:
            mime, content = self.assets[path]
            return 200, mime, content, None
        if method == "GET" and path == "/status":
            return self.result(200, self.pairing.status())
        if method == "POST":
            if headers.get("origin") != self.origin or headers.get("content-type") != "application/json":
                return self.result(403, {"error": "untrusted_origin"})
            data = json.loads(body)
            if path == "/session" and data == {}:
                return self.result(200, {"token": await self.pairing.start()})
        token = headers.get("x-pairing-session", "")
        if (method, path) in {("GET", "/session/frame"), ("POST", "/session/input"), ("POST", "/session/end")}:
            if not TOKEN.fullmatch(token):
                raise SessionRequired
            if method == "GET":
                state, image, view_id = await self.pairing.frame(token)
                if image:
                    return 200, "image/jpeg", image, view_id
                return self.result(200, {"state": state})
            if path == "/session/input":
                view_id = headers.get("x-bridge-view", "")
                if not VIEW.fullmatch(view_id):
                    raise ValueError
                await self.pairing.event(token, view_id, data)
            elif data == {}:
                await self.pairing.close(token)
            else:
                raise ValueError
            return self.result(200, {})
        return self.result(404, {})

    @staticmethod
    def result(status, data):
        return status, "application/json", json.dumps(data).encode(), None

    async def serve(self, reader, writer):
        try:
            async with asyncio.timeout(25):
                request, *lines = (await reader.readuntil(b"\r\n\r\n")).decode("ascii").split("\r\n")[:-2]
                method, path, proto = request.split(" ")
                if proto not in {"HTTP/1.0", "HTTP/1.1"} or not path.startswith("/"):
                    raise ValueError
                headers = {}
                for line in lines:
                    name, sep, value = line.partition(":")
                    if not sep or not HEADER.fullmatch(name) or name.lower() in headers:
                        raise ValueError
                    headers[name.lower()] = value.strip()
                length = int(headers.get("content-length", "0"))
                if "transfer-encoding" in headers or not 0 <= length <= 8192:
                    raise ValueError
                body = await reader.readexactly(length)
                status, mime, output, view_id = await self.dispatch(method, path, headers, body)
        except (ValueError, UnicodeError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, RecursionError):
            status, mime, output, view_id = self.result(400, {})
        except SessionRequired:
            status, mime, output, view_id = self.result(410, {"error": "session_ended"})
        except Unavailable:
            status, mime, output, view_id = self.result(409, {"error": "busy"})
        except Exception:
            status, mime, output, view_id = self.result(503, {})
        view_header = f"X-Bridge-View: {view_id}\r\n" if view_id else ""
        try:
            writer.write(
                f"HTTP/1.1 {status} {REASONS[status]}\r\nContent-Type: {mime}\r\n"
                f"Content-Length: {len(output)}\r\nConnection: close\r\n{view_header}"
                "Cache-Control: private, no-store\r\nReferrer-Policy: no-referrer\r\n"
                "X-Content-Type-Options: nosniff\r\n"
                "Content-Security-Policy: default-src 'self'; img-src 'self' blob:; "
                "object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'\r\n\r\n".encode()
                + output
            )
            await writer.drain()
        except ConnectionError:
            pass
        finally:
            writer.close()
