"""Start the dedicated browser and serve its private API."""

import asyncio
from contextlib import AsyncExitStack
import os
from pathlib import Path
import signal

from playwright.async_api import Error, async_playwright

from .api import API
from .browser import Browser, INBOX, INBOX_OBSERVER, launch
from .console import Console, OWNER_ID, secure_origin
from .pairing import Pairing
from .store import Store


def container_oom_kills():
    try:
        stats = Path("/sys/fs/cgroup/memory.events").read_text()
    except OSError:
        return None
    for line in stats.splitlines():
        key, _, count = line.partition(" ")
        if key == "oom_kill":
            return int(count)
    return None


async def connect(driver, child):
    for _ in range(40):
        if child.returncode is not None:
            break
        try:
            return await driver.chromium.connect_over_cdp("http://127.0.0.1:9222", timeout=750)
        except Error:
            await asyncio.sleep(0.25)
    raise RuntimeError("Chromium did not open its private control port")


async def run(state):
    run_dir = state / "run"
    run_dir.mkdir(mode=0o700, exist_ok=True)
    (run_dir / "pairing.active").unlink(missing_ok=True)
    (run_dir / "pair.sock").unlink(missing_ok=True)
    api_path = run_dir / "api.sock"
    api_path.unlink(missing_ok=True)
    ui_origin = os.environ.get("BRIDGE_UI_ORIGIN", "")
    ui_owner = os.environ.get("BRIDGE_UI_OWNER_UID", "")
    if ui_origin:
        secure_origin(ui_origin)
        if not OWNER_ID.fullmatch(ui_owner):
            raise ValueError("BRIDGE_UI_OWNER_UID must be a valid Authentik user identifier")
    ui_path = Path(os.environ.get("BRIDGE_UI_SOCKET", str(run_dir / "ui.sock")))
    if ui_origin:
        reserved = {api_path, run_dir / "pair.sock", run_dir / "pair.lock", run_dir / "pairing.active"}
        if not ui_path.is_absolute() or ui_path.resolve() in {path.resolve() for path in reserved} or ui_path.is_symlink():
            raise ValueError("BRIDGE_UI_SOCKET must be an absolute path dedicated to the console")
        if ui_path.exists():
            if not ui_path.is_socket():
                raise ValueError("BRIDGE_UI_SOCKET already exists and is not a socket")
            ui_path.unlink()
    ui_started = False
    store = Store(state)
    initial_oom_kills = container_oom_kills()
    child = await launch(state)
    try:
        async with async_playwright() as driver:
            session = await connect(driver, child)
            context = session.contexts[0]
            crashed = asyncio.Event()

            def watch_page(page):
                page.on("crash", lambda _: crashed.set())

            context.on("page", watch_page)
            for page in context.pages:
                watch_page(page)
            page = context.pages[0] if context.pages else await context.new_page()
            browser = Browser(page, store)
            await context.expose_binding("__apolloGoogleMessagesReceive", browser.receive)
            await context.add_init_script(INBOX_OBSERVER)
            await page.goto(INBOX, wait_until="commit", timeout=12_000)
            async with AsyncExitStack() as servers:
                await servers.enter_async_context(
                    await asyncio.start_unix_server(API(browser).serve, api_path, limit=16_384)
                )
                api_path.chmod(0o600)
                if ui_origin:
                    pairing = Pairing(browser, run_dir, (Error, TimeoutError))
                    await servers.enter_async_context(
                        await asyncio.start_unix_server(Console(pairing, ui_origin, ui_owner).serve, ui_path, limit=16_384)
                    )
                    ui_started = True
                    ui_path.chmod(0o660)
                    servers.push_async_callback(pairing.shutdown)
                while child.returncode is None and session.is_connected() and not crashed.is_set():
                    if initial_oom_kills is not None:
                        oom_kills = container_oom_kills()
                        if oom_kills is not None and oom_kills > initial_oom_kills:
                            raise RuntimeError("The container killed a process after running out of memory")
                    try:
                        if ui_origin:
                            await pairing.expire()
                        await browser.scan()
                    except (Error, OSError, ValueError):
                        browser.ready = False
                    await asyncio.sleep(2)
            raise RuntimeError("The bridge browser stopped, disconnected, or crashed")
    finally:
        api_path.unlink(missing_ok=True)
        if ui_started and ui_path.is_socket():
            ui_path.unlink(missing_ok=True)
        if child.returncode is None:
            child.terminate()
            try:
                async with asyncio.timeout(5):
                    await child.wait()
            except TimeoutError:
                child.kill()
                await child.wait()


async def main():
    loop = asyncio.get_running_loop()
    task = asyncio.current_task()
    loop.add_signal_handler(signal.SIGTERM, task.cancel)
    try:
        await run(Path(os.environ.get("BRIDGE_STATE", "/state")))
    except asyncio.CancelledError:
        pass
    finally:
        loop.remove_signal_handler(signal.SIGTERM)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        asyncio.run(main())
    except RuntimeError as error:
        raise SystemExit(str(error))
