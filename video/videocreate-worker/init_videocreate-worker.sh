#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

ensure_aigc_dir() {
  local dir="$1"
  if mkdir -p "$dir" 2>/dev/null; then
    chmod 755 "$dir" 2>/dev/null || true
  else
    sudo mkdir -p "$dir"
    sudo chown -R aigc:aigc "$dir"
    sudo chmod -R 755 "$dir"
  fi
}

echo "init host directories for videocreate-worker (3 GPU workers)..."

for idx in 1 2 3; do
  LOG_DIR="/home/aigc/data/aioutput/worker-logs/videocreate-worker-${idx}-logs"
  SSH_CTRL_DIR="/home/aigc/data/ssh_control/videocreate-worker-${idx}"

  ensure_aigc_dir "${LOG_DIR}"
  ensure_aigc_dir "${LOG_DIR}/claude"
  ensure_aigc_dir "${LOG_DIR}/codex"
  ensure_aigc_dir "${LOG_DIR}/grok"
  ensure_aigc_dir "${SSH_CTRL_DIR}"
done

ensure_aigc_dir /home/aigc/data/aioutput/htmlvideos
ensure_aigc_dir /home/aigc/data/agent/gemini/antigravity-cli
cp conf/agy_settings.json /home/aigc/data/agent/gemini/antigravity-cli/settings.json

if [ ! -f /home/aigc/data/env/.env_modelkey ]; then
  echo "HINT: /home/aigc/data/env/.env_modelkey not found yet."
  echo "      Please create it from conf/env_modelkey_example (shared model keys)."
fi

if [ ! -f /home/aigc/data/env/.env_videocreate ]; then
  echo "HINT: /home/aigc/data/env/.env_videocreate not found yet."
  echo "      Please create it from conf/env_videocreate_example."
fi

echo "videocreate-worker host directory setup completed!"
for idx in 1 2 3; do
  echo "--- worker-${idx} ---"
  ls -la "/home/aigc/data/aioutput/worker-logs/videocreate-worker-${idx}-logs"
  ls -la "/home/aigc/data/ssh_control/videocreate-worker-${idx}"
done
ls -la /home/aigc/data/aioutput/htmlvideos
