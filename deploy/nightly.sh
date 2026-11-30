#!/usr/bin/env bash
# Nightly job (02:30 by the systemd timer or cron line in the README): fresh prices.
#
#   1. re-scrape every enabled store, ignoring the page cache (--fresh), so prices and
#      stock are today's; stores run in parallel, each at its own polite rate
#   1b. download new product images as local thumbnails (data/thumbs/; resumable), and
#       upload them to the higgs-images Worker for the hosted page (skipped if not set up)
#   2. re-apply the category rules to the stored catalog
#   3. let the local qwen3 place what is still in "other" (cached: only new products)
#   4. recompute which listings are the same product across stores (needs the final
#      categories, so after steps 2-3)
#   5. refresh the search indexes (only changed products are re-embedded)
#
# Heavy on the CPU and on Ollama, which is why it runs at night: searches during this
# job skip the meaning-based list after 3 s instead of waiting.

set -euo pipefail  # stop on the first error, on unset variables, and on failures in pipes
cd "$(dirname "$0")/.."  # the project root, wherever the job is started from
source .venv/bin/activate
mkdir -p data/logs

# flock: one job at a time. If the weekly discovery is still running, wait for it.
exec 9> data/jobs.lock
flock 9

echo "== nightly job started $(date -Is)"
higgs scrape --no-llm --fresh --workers 8
higgs thumbs              # new and changed product images -> data/thumbs/ (failures retried)
higgs push-images         # their photos -> the higgs-images Worker (R2), for the hosted page
higgs rates               # official USD/EUR rates for budgets in $ or € (keeps the last on failure)
higgs reclassify
higgs classify --local
higgs regroup
higgs index
higgs coverage
echo "== nightly job finished $(date -Is)"
