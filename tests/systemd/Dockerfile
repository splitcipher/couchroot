# Disposable systemd execution tests, never a deployment image.
FROM node:24-bookworm-slim@sha256:55fb5f5a527ea2c5c4a95f963e48ef90aa38c7b346054fdc8ee9957a2b55d205
RUN apt-get update -qq && apt-get install -y --no-install-recommends \
    python3 systemd systemd-sysv util-linux && rm -rf /var/lib/apt/lists/*
ENV container=docker COUCHROOT_SYSTEMD_CONTAINER=1
STOPSIGNAL SIGRTMIN+3
CMD ["/sbin/init"]
