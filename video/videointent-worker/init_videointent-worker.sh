#!/usr/bin/env bash
set -euo pipefail

echo "init host directories for videointent-worker..."

sudo mkdir -p /home/aigc/data/aioutput/worker-logs/videointent-worker-logs
sudo mkdir -p /home/aigc/data/aioutput/worker-logs/videointent-worker-logs/claude
sudo mkdir -p /home/aigc/data/aioutput/worker-logs/videointent-worker-logs/api-bodies
sudo chown -R aigc:aigc /home/aigc/data/aioutput/worker-logs/videointent-worker-logs
sudo chmod -R 755 /home/aigc/data/aioutput/worker-logs/videointent-worker-logs

sudo mkdir -p /home/aigc/data/aioutput/htmlvideo-intents
sudo chown -R aigc:aigc /home/aigc/data/aioutput/htmlvideo-intents
sudo chmod -R 755 /home/aigc/data/aioutput/htmlvideo-intents

if [ ! -f /home/aigc/data/env/.env_modelkey ]; then
  echo "HINT: /home/aigc/data/env/.env_modelkey not found yet."
  echo "      Please create it from conf/env_modelkey_example (shared model keys)."
fi

if [ ! -f /home/aigc/data/env/.env_videointent ]; then
  echo "HINT: /home/aigc/data/env/.env_videointent not found yet."
  echo "      Please create it from conf/env_videointent_example."
fi

echo "videointent-worker host directory setup completed!"
ls -la /home/aigc/data/aioutput/worker-logs/videointent-worker-logs
ls -la /home/aigc/data/aioutput/htmlvideo-intents
