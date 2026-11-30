#!/bin/sh
set -eu

tr -d '\r' < /workspace/crontab.txt > /tmp/agent-crontab
crontab /tmp/agent-crontab
rm -f /tmp/agent-crontab

touch /workspace/cron.log
mkdir -p /workspace/artifacts /workspace/products /workspace/www/games /workspace/secrets/solana
chmod 0700 /workspace/secrets /workspace/secrets/solana
chmod 0600 /workspace/.env 2>/dev/null || true

mkdir -p /root/.config/solana
if [ -f /workspace/secrets/solana/id.json ] && [ ! -e /root/.config/solana/id.json ]; then
  ln -s /workspace/secrets/solana/id.json /root/.config/solana/id.json
fi
chmod 0644 /workspace/memory.md /workspace/vitals.json /workspace/AUTONOMY_POLICY.md 2>/dev/null || true

python3 /workspace/telegram_monitor.py &
python3 /workspace/metrics_reporter.py &
uvicorn dashboard:app --host 0.0.0.0 --port 8080 --app-dir /workspace &

exec cron -f
