FROM docker.io/library/python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
LABEL org.opencontainers.image.source="https://github.com/DEADSEC-SECURITY/google-messages-browser-bridge" \
      org.opencontainers.image.licenses="MIT"
RUN apt-get update && apt-get install --no-install-recommends -y \
      ca-certificates chromium chromium-sandbox fonts-liberation fonts-noto-color-emoji \
      novnc tini util-linux websockify x11vnc xauth xvfb \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir playwright==1.65.2
WORKDIR /opt/bridge
COPY bridge bridge
COPY bridge-start bridge-pair /usr/local/bin/
COPY LICENSE browser-seccomp.json /opt/bridge/
RUN install -d -m 0700 -o 10001 -g 10001 /state
USER 10001:10001
ENV PYTHONDONTWRITEBYTECODE=1
STOPSIGNAL SIGTERM
ENTRYPOINT ["/usr/bin/tini", "-g", "--", "bridge-start"]
