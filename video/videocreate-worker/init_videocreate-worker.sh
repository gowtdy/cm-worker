#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

echo "init host directories for videocreate-worker..."

sudo mkdir -p /home/aigc/data/aioutput/worker-logs/videocreate-worker-logs
sudo mkdir -p /home/aigc/data/aioutput/worker-logs/videocreate-worker-logs/claude
sudo mkdir -p /home/aigc/data/aioutput/worker-logs/videocreate-worker-logs/codex
sudo mkdir -p /home/aigc/data/aioutput/worker-logs/videocreate-worker-logs/grok
sudo chown -R aigc:aigc /home/aigc/data/aioutput/worker-logs/videocreate-worker-logs
sudo chmod -R 755 /home/aigc/data/aioutput/worker-logs/videocreate-worker-logs

sudo mkdir -p /home/aigc/data/aioutput/htmlvideos
sudo chown -R aigc:aigc /home/aigc/data/aioutput/htmlvideos
sudo chmod -R 755 /home/aigc/data/aioutput/htmlvideos

sudo mkdir -p /home/aigc/data/ssh_control/videocreate-worker
sudo chown -R aigc:aigc /home/aigc/data/ssh_control/videocreate-worker
sudo chmod -R 755 /home/aigc/data/ssh_control/videocreate-worker

sudo mkdir -p /home/aigc/data/agent/gemini/antigravity-cli
sudo chown -R aigc:aigc /home/aigc/data/agent/gemini/antigravity-cli
sudo chmod -R 755 /home/aigc/data/agent/gemini/antigravity-cli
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
ls -la /home/aigc/data/aioutput/worker-logs/videocreate-worker-logs
ls -la /home/aigc/data/aioutput/htmlvideos
