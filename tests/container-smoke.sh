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
