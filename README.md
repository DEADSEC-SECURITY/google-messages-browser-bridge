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
  ghcr.io/deadsec-security/google-messages-browser-bridge:0.1.2
```

The [public GitHub package](https://github.com/users/DEADSEC-SECURITY/packages/container/package/google-messages-browser-bridge) supports anonymous pulls. Use the published digest for managed deployments. The container requires Linux
unprivileged user namespaces and Chromium's sandbox. See the deployment
examples and the seccomp source attribution in `NOTICE`.

### Web pairing with Authentik

The optional pairing console shows connection status and lets the owner reopen
Google Messages pairing in a regular browser tab. It opens Google's actual
sign-in page inside the bridge's browser. Complete Google's phone confirmation
when prompted. After pairing, the console stops sharing the tab and the bridge
uses the paired tab for sync in the same browser profile.

1. In Authentik, create a single-application forward-auth proxy provider,
   set its external host to the console's HTTPS URL, and assign it to an
   outpost. Give access to the owner. Record the owner's `X-Authentik-Uid`
   value from Authentik.
2. Give the bridge and Caddy a dedicated shared socket directory. It must be
   writable by the bridge's UID and traversable by the shared group. Mount it
   at `/run/bridge-ui` in both containers, and run Caddy with the bridge's group
   as a supplementary group. For the default container UID and GID, one host
   layout is `sudo install -d -m 0750 -o 10001 -g 10001 /srv/bridge-ui`.
3. Add `BRIDGE_UI_ORIGIN=https://messages.example.com`,
   `BRIDGE_UI_OWNER_UID=<owner uid>`, and
   `BRIDGE_UI_SOCKET=/run/bridge-ui/ui.sock` to the bridge's environment.
   Mount `/srv/bridge-ui` there. The archive and browser profile stay mounted
   privately in the bridge container.
4. Set `BRIDGE_UI_FQDN=messages.example.com`, `BRIDGE_UI_OWNER_UID`, and
   `AUTHENTIK_OUTPOST` for Caddy. Use the
   [example Caddyfile](examples/authentik/Caddyfile) with Caddy on the Docker
   host or on the same host as the socket. Use an HTTPS outpost URL when it
   runs across the network. Open the console's HTTPS URL and select
   **Open pairing**.

The console opens a single pairing session for up to 15 minutes. The socket
contains the pairing UI only and must be reachable solely by the trusted
authenticating proxy. Keep credentials and session frames out of proxy logs.
Browser control is limited to the Google pairing tab and supported Google
Account sign-in routes. Sign-in methods that need a security key or passkey
attached to the browser host may require the local pairing procedure.

### Local pairing fallback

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
| GET | `/api/conversations?limit=30&before=…&before_id=…` | Locally known threads with a stable cursor |
| GET | `/api/conversations/{id}/messages?before=…&before_id=…` | Recent text and a stable history cursor |
| GET | `/api/conversations/{id}/history` | Count, timestamps, missing direction, and last web boundary check |
| GET | `/api/search?q=phrase&limit=30` | Case-insensitive archive search |
| POST | `/api/send` | Direct reply with `conversation_id`, `generation`, `recipient` and `message` |

Sending requires a visible, uniquely identified international phone number in
the selected conversation. A successful result requires a fresh outgoing bubble
in that conversation. Check the phone after an ambiguous send before trying
again. The optional application adapter owns human approval and batching.

The bridge scrolls through the conversation list, checks Google's Archived
view, and follows history in each conversation until the web client stops
showing older messages. It checks incomplete histories again. Opening a thread
for collection can mark it read. The archive records the last observed web
boundary for each conversation. A missing boundary means coverage is unverified,
and an observed boundary describes Google's web client at that time. For
older bridge data, direction remains unknown until the bridge sees the message
again and can verify its direction. Google supports one
active paired computer at a time, and the phone must remain online for live
activity. Attachments, group sends, account switching within a state directory,
and full phone backup are outside this release.

## Development and releases

Run `python -B -m unittest discover -s tests -v` for local tests. GitHub Actions
builds and smoke-tests the Linux AMD64 image. A version tag publishes the tested
image to GitHub Container Registry with version and commit tags using the
repository's built-in `GITHUB_TOKEN`. Roll deployments to an explicitly
reviewed digest.

Source is available under the MIT license.
