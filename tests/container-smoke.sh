#!/bin/sh
set -eu
image=$1
container=$(docker run -d --network none --read-only   --tmpfs /tmp:rw,nosuid,nodev,mode=1777,size=128m   --tmpfs /state:rw,nosuid,nodev,uid=10001,gid=10001,mode=0700   --cap-drop ALL --cap-add SYS_CHROOT --security-opt no-new-privileges   --security-opt apparmor=unconfined --security-opt "seccomp=$PWD/browser-seccomp.json"   --shm-size 192m -e BRIDGE_DEBUG_START=1 "$image")
trap 'docker rm -f "$container" >/dev/null' EXIT
for attempt in $(seq 1 25); do
  if docker exec "$container" python -B -c '
import socket
with socket.socket(socket.AF_UNIX) as connection:
    connection.settimeout(3)
    connection.connect("/state/run/api.sock")
    connection.sendall(b"GET /health HTTP/1.1\r\nHost: local\r\n\r\n")
    assert connection.recv(1024).startswith(b"HTTP/1.1 200")
' 2>/dev/null; then
    break
  fi
  if [ "$attempt" -eq 25 ]; then docker logs "$container"; exit 1; fi
  sleep 1
done

# A renderer crash can leave Chromium and the Python HTTP listener running.
# The bridge must exit so the container supervisor can restart it.
docker exec -d "$container" python -B -c '
import asyncio

from playwright.async_api import Error, async_playwright

async def crash_page():
    async with async_playwright() as driver:
        browser = await driver.chromium.connect_over_cdp("http://127.0.0.1:9222", timeout=3000)
        context = browser.contexts[0]
        page = await context.new_page()
        await page.set_content("<p>Renderer crash fixture</p>")
        session = await context.new_cdp_session(page)
        try:
            async with asyncio.timeout(5):
                await session.send("Page.crash")
        except (Error, TimeoutError):
            pass

asyncio.run(crash_page())
'
for attempt in $(seq 1 20); do
  if [ "$(docker inspect --format '{{.State.Status}}' "$container")" = exited ]; then
    test "$(docker inspect --format '{{.State.ExitCode}}' "$container")" -eq 1
    docker logs "$container" 2>&1 | grep -F 'The bridge browser stopped, disconnected, or crashed'
    exit 0
  fi
  sleep 1
done
docker logs "$container"
echo 'The bridge stayed running after its browser page crashed' >&2
exit 1
