#!/usr/bin/env bash
# Weekly job (Sunday 01:00 by the systemd timer or cron line in the README): find, vet
# and add new stores (config/discovery.yaml), then index the products of any store added.
# Decisions are logged in docs/stores.md under "Store discovery log".

set -euo pipefail
cd "$(dirname "$0")/.."
source .venv/bin/activate
mkdir -p data/logs

exec 9> data/jobs.lock  # shared with nightly.sh: the two never run at the same time
flock 9

echo "== weekly discovery started $(date -Is)"
higgs discover
higgs index
echo "== weekly discovery finished $(date -Is)"
