#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

export AIGC_UID="${AIGC_UID:-$(id -u aigc 2>/dev/null || echo 1001)}"
export AIGC_GID="${AIGC_GID:-$(id -g aigc 2>/dev/null || echo 1001)}"

if [ "$#" -gt 0 ]; then
  echo "starting selected videocreate workers ($*) with AIGC_UID=${AIGC_UID} AIGC_GID=${AIGC_GID}"
  docker compose -f docker-compose.yml up -d "$@"
else
  echo "starting videocreate-worker-1/2/3 (GPU 1/2/3, concurrency=1 each) with AIGC_UID=${AIGC_UID} AIGC_GID=${AIGC_GID}"
  docker compose -f docker-compose.yml up -d
fi
