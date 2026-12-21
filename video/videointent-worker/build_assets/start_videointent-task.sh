#!/bin/sh
set -e

mkdir -p /app/log /app/log/claude /app/log/api-bodies /app/videos
export PATH="$HOME/.local/bin:$PATH"

NODE_HOST="${HOSTNAME:-$(hostname)}"

exec env PYTHONPATH=/app celery -A videointent_task worker \
  -Q us_videointent_queue \
  -n "videointent@${NODE_HOST}" \
  --pool=threads \
  --concurrency="${CELERY_CONCURRENCY:-4}" \
  --prefetch-multiplier="${CELERY_PREFETCH_MULTIPLIER:-1}" \
  --loglevel="${CELERY_LOGLEVEL:-info}"
