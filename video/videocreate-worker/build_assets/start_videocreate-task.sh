#!/bin/sh
set -e

RUNTIME_HOME="${HOME:-$(getent passwd "$(id -u)" | cut -d: -f6)}"
if [ -d /mnt/ssh-keys ] && [ -n "$RUNTIME_HOME" ]; then
  SSH_DIR="$RUNTIME_HOME/.ssh"
  mkdir -p "$RUNTIME_HOME"
  rm -rf "$SSH_DIR"
  mkdir -p "$SSH_DIR"
  cp -r /mnt/ssh-keys/. "$SSH_DIR/" 2>/dev/null || true
fi

SSH_DIR="${RUNTIME_HOME:-$HOME}/.ssh"
if [ -d "$SSH_DIR" ] && [ -w "$SSH_DIR" ]; then
  chmod 700 "$SSH_DIR"
  if [ -f "$SSH_DIR/id_rsa" ]; then
    chmod 600 "$SSH_DIR/id_rsa"
  fi
  if [ -f "$SSH_DIR/id_ed25519" ]; then
    chmod 600 "$SSH_DIR/id_ed25519"
  fi
  if [ -f "$SSH_DIR/known_hosts" ]; then
    chmod 644 "$SSH_DIR/known_hosts"
  fi
fi

export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
export PRODUCER_PAGE_NAVIGATION_TIMEOUT_MS="${PRODUCER_PAGE_NAVIGATION_TIMEOUT_MS:-60000}"
export PATH="$HOME/.local/bin:$PATH"

NODE_HOST="${HOSTNAME:-$(hostname)}"

exec env PYTHONPATH=/app celery -A videocreate_task worker \
  -Q us_videocreate_queue \
  -n "videocreate@${NODE_HOST}" \
  --pool=threads \
  --concurrency="${CELERY_CONCURRENCY:-1}" \
  --prefetch-multiplier="${CELERY_PREFETCH_MULTIPLIER:-1}" \
  --loglevel="${CELERY_LOGLEVEL:-info}"
