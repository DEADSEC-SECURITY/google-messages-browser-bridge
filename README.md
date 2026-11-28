# Google Messages Browser Bridge

A self-hosted SMS and RCS bridge for a single Google Messages for Web session.
The browser pairs normally through Google and the Android phone. An adapter reads
the visible page, archives text locally in SQLite, and provides search, conversation
history, and direct replies through an HTTP API on a private Unix socket.

The project is an independent pilot. Google still provides its web and phone
services. The browser, profile, archive, and API run on the same machine.

## Run on a Linux Docker host

```sh
mkdir -m 700 bridge-state
sudo chown 10001:10001 bridge-state
docker run -d --name google-messages-bridge --restart unless-stopped \
  --read-only --tmpfs /tmp:rw,nosuid,nodev,mode=1777,size=128m \
  --cap-drop ALL --cap-add SYS_CHROOT --security-opt no-new-privileges \
  --security-opt apparmor=unconfined \
  --security-opt seccomp="$PWD/browser-seccomp.json" \
  --shm-size 256m --pids-limit 380 --memory 2g \
  --mount "type=bind,source=$PWD/bridge-state,target=/state" \
  elgon2003/google-messages-browser-bridge:0.1.2
```

Use the published digest for managed deployments. The container requires Linux
unprivileged user namespaces and Chromium's sandbox. See the deployment
examples and the seccomp source attribution in `NOTICE`.

Run `docker exec -it google-messages-bridge bridge-pair` on the Docker host.
While that command runs, the private noVNC page and WebSocket are available on
`bridge-state/run/pair.sock`. Forward the socket through trusted SSH using an
account permitted to access it, or use a local Unix-to-loopback proxy.
Open `http://127.0.0.1:6168/vnc.html?autoconnect=1&resize=scale&path=websockify`
through that forward. Sign in on Google's own page and match the emoji on the
phone. Close the pairing session afterward. The screen expires after 15 minutes.
Each deployment uses its own profile. Keep the profile and archive private and
use a fresh state directory if pairing a different account.

## Local API

Query with `curl --unix-socket bridge-state/run/api.sock http://localhost/health`
as the archive owner or through an authorized local adapter. The socket grants
access to private history and can send messages. Mount or share it only with a
process trusted to approve sends.

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/health` | Process and rendered inbox readiness |
| GET | `/pairing` | Current pairing generation for binding approvals |
| GET | `/api/conversations?limit=30` | Recent locally known threads |
| GET | `/api/conversations/{id}/messages?before=…&before_id=…` | Recent text and a stable history cursor |
| GET | `/api/search?q=phrase&limit=30` | Case-insensitive archive search |
| POST | `/api/send` | Direct reply with `conversation_id`, `generation`, `recipient` and `message` |

Sending requires a visible, uniquely identified international phone number in
the selected conversation. A successful result requires a fresh outgoing bubble
in that conversation. Check the phone after an ambiguous send before trying
again. The optional application adapter owns human approval and batching.

The bridge polls displayed inbox rows and follows the web UI's history controls.
Opening a thread for collection can mark it read. Coverage depends on the
messages, conversations, and timestamps Google renders. Google supports one
active paired computer at a time, and the phone must remain online for live
activity. Attachments, group sends, account switching within a state directory,
and full phone backup are outside this release.

## Development and releases

Run `python -B -m unittest discover -s tests -v` for local tests. GitHub Actions
builds and smoke-tests the Linux AMD64 image. A version tag publishes the tested
image with version and commit tags. Set the registry credential in GitHub Actions
as `DOCKERHUB_TOKEN`. Roll deployments to an explicitly reviewed digest.

Source is available under the MIT license.
