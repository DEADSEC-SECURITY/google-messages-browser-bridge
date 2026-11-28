"""Start the dedicated browser and serve its private API."""

import asyncio
import os
from pathlib import Path
import signal

from playwright.async_api import Error, async_playwright

from .api import API
from .browser import Browser, launch
from .store import Store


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
    store = Store(state)
    child = await launch(state)
    try:
        async with async_playwright() as driver:
            session = await connect(driver, child)
            page = session.contexts[0].pages[0]
            browser = Browser(page, store)
            async with await asyncio.start_unix_server(API(browser).serve, api_path, limit=16_384):
                api_path.chmod(0o600)
                while child.returncode is None:
                    try:
                        await browser.scan()
                    except (Error, OSError, ValueError):
                        browser.ready = False
                    await asyncio.sleep(2)
            raise RuntimeError("Chromium stopped")
    finally:
        api_path.unlink(missing_ok=True)
        if child.returncode is None:
            child.terminate()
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
