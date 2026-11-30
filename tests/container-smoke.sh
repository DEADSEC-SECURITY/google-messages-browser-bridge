#!/bin/sh
set -eu
image=$1
container=$(docker run -d --network none --read-only \
  --memory 768m --memory-swap 768m \
  --tmpfs /tmp:rw,nosuid,nodev,mode=1777,size=128m \
  --tmpfs /state:rw,nosuid,nodev,uid=10001,gid=10001,mode=0700 \
  --cap-drop ALL --cap-add SYS_CHROOT --security-opt no-new-privileges \
  --security-opt apparmor=unconfined --security-opt "seccomp=$PWD/browser-seccomp.json" \
  --shm-size 192m -e BRIDGE_DEBUG_START=1 "$image")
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

# An OOM kill of a child can leave the HTTP listener running. Trigger a kill
# inside this memory-limited container and verify the bridge exits for restart.
docker exec -d "$container" python -B -c '
from pathlib import Path

Path("/proc/self/oom_score_adj").write_text("1000")
blocks = []
for _ in range(64):
    block = bytearray(16 * 1024**2)
    block[::4096] = b"x" * (len(block) // 4096)
    blocks.append(block)
raise SystemExit("The OOM fixture exceeded the expected memory limit")
'
for attempt in $(seq 1 20); do
  if [ "$(docker inspect --format '{{.State.Status}}' "$container")" = exited ]; then
    test "$(docker inspect --format '{{.State.ExitCode}}' "$container")" -eq 1
    docker logs "$container" 2>&1 | grep -F 'The container killed a process after running out of memory'
    exit 0
  fi
  sleep 1
done
docker logs "$container"
echo 'The bridge stayed running after the container ran out of memory' >&2
exit 1
