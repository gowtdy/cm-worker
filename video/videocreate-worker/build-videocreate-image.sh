#!/usr/bin/env bash
# 构建 videocreate-worker 镜像（基于 htmlframes-image:0.1）
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

IMAGE_TAG="${IMAGE_TAG:-videocreate-worker-image:0.1}"

if [ -x "$SCRIPT_DIR/../../common/sync_cmwk_common.sh" ]; then
  "$SCRIPT_DIR/../../common/sync_cmwk_common.sh" "$SCRIPT_DIR"
fi

echo "Building ${IMAGE_TAG}..."
docker build -t "${IMAGE_TAG}" -f Dockerfile .
echo "Build complete: ${IMAGE_TAG}"
