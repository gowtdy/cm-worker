#!/usr/bin/env bash
set -euo pipefail

TARGET="${1:-1}"
case "$TARGET" in
  1|2|3)
    CONTAINER="videocreate-worker-${TARGET}"
    ;;
  *)
    CONTAINER="${TARGET}"
    ;;
esac

exec docker exec -it "${CONTAINER}" bash
