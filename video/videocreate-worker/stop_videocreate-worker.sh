#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

if [ "$#" -gt 0 ]; then
  docker compose -f docker-compose.yml stop "$@"
  docker compose -f docker-compose.yml rm -f "$@"
else
  docker compose -f docker-compose.yml down --remove-orphans
fi
