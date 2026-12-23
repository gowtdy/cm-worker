#!/usr/bin/env bash
set -e

# Runtime alignment: create aigc user with host UID/GID (default 1001)
AIGC_UID=${AIGC_UID:-1001}
AIGC_GID=${AIGC_GID:-1001}

# Create group and user if they do not exist (ignore errors if ID already in use)
getent group aigc >/dev/null 2>&1 || groupadd -g "$AIGC_GID" aigc 2>/dev/null || true
getent passwd aigc >/dev/null 2>&1 || useradd -m -s /bin/bash -u "$AIGC_UID" -g "$AIGC_GID" aigc 2>/dev/null || true

# Ensure /home/aigc exists and is writable by aigc (may be pre-created as root by Docker volume mounts)
mkdir -p /home/aigc
chown aigc:aigc /home/aigc

# Only chown writable runtime directories; avoid recursive chown on /app which contains :ro bind mounts
for dir in /app /app/data /app/log /app/log/claude /app/log/codex /app/log/grok /app/output /app/data/ssh_control /app/videos; do
  if [ -d "$dir" ] && [ -w "$dir" ]; then
    chown aigc:aigc "$dir" 2>/dev/null || true
  fi
done

for dir in /app/output /app/data/ssh_control; do
  if [ -d "$dir" ] && [ -w "$dir" ]; then
    chown -R aigc:aigc "$dir" 2>/dev/null || true
  fi
done

exec gosu aigc "$@"
