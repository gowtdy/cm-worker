#!/bin/sh
set -e

if [ -d /mnt/ssh-keys ]; then
  RUNTIME_HOME="${HOME:-$(getent passwd "$(id -u)" | cut -d: -f6)}"
  if [ -n "$RUNTIME_HOME" ]; then
    mkdir -p "$RUNTIME_HOME"
    ln -snf /mnt/ssh-keys "$RUNTIME_HOME/.ssh"
  fi
fi

if [ -d "$HOME/.ssh" ]; then
  chmod 700 "$HOME/.ssh"
  if [ -f "$HOME/.ssh/id_rsa" ]; then
    chmod 600 "$HOME/.ssh/id_rsa"
  fi
  if [ -f "$HOME/.ssh/known_hosts" ]; then
    chmod 644 "$HOME/.ssh/known_hosts"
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
