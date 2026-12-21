#!/usr/bin/env bash
# 构建 videointent-worker 轻量镜像（默认基于 python-image:0.4）
# 用法：
#   ./build-videointent-image.sh                 # 默认 BUILD_REGION=cn
#   BUILD_REGION=intl ./build-videointent-image.sh
#   BASE_IMAGE=python-image:0.4 ./build-videointent-image.sh
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

BUILD_REGION="${BUILD_REGION:-${1:-cn}}"
BASE_IMAGE="${BASE_IMAGE:-python-image:0.5}"
IMAGE_TAG="${IMAGE_TAG:-videointent-worker-image:0.1}"

if [ -x "$SCRIPT_DIR/../../common/sync_cmwk_common.sh" ]; then
  "$SCRIPT_DIR/../../common/sync_cmwk_common.sh" "$SCRIPT_DIR"
fi

if ! docker image inspect "${BASE_IMAGE}" >/dev/null 2>&1; then
  PY_IMAGE_DIR="$(cd "$SCRIPT_DIR/../../../aiflow-images/base-images/python-image" 2>/dev/null && pwd || true)"
  echo "ERROR: base image '${BASE_IMAGE}' not found locally." >&2
  if [ -n "${PY_IMAGE_DIR}" ]; then
    if [ "${BUILD_REGION}" = "cn" ]; then
      echo "Please build it first: (cd \"${PY_IMAGE_DIR}\" && ./build-python-image-cn.sh)" >&2
    else
      echo "Please build it first: (cd \"${PY_IMAGE_DIR}\" && ./build-python-image.sh)" >&2
    fi
  fi
  exit 1
fi

echo "Building ${IMAGE_TAG} (BASE_IMAGE=${BASE_IMAGE}, BUILD_REGION=${BUILD_REGION})..."
docker build \
  --build-arg "BASE_IMAGE=${BASE_IMAGE}" \
  --build-arg "BUILD_REGION=${BUILD_REGION}" \
  -t "${IMAGE_TAG}" \
  -f Dockerfile .

echo "Build complete: ${IMAGE_TAG}"
