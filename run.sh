#!/usr/bin/env bash
# Demo launcher: run `higgs find` from the project's virtual environment.
#
# Usage (from anywhere):
#   ./run.sh "RTX 4060"                 search the catalog, then the web
#   ./run.sh "RTX 4060 under 1500 GEL"  with a budget (also: "1500 ლარამდე")
#   ./run.sh "ESP32-WROOM-32" --ai      plus a short recommendation from the local qwen3:8b
#   ./run.sh "RTX 4060" --no-web        catalog only
#   ./run.sh web                        the parts finder web page (opens the browser)
#   ./run.sh ask "RTX 5060 under 2000 GEL"  the AI agent: searches, maybe the web, checks the price
#   ./run.sh --help                     all options
#
# Other arguments are passed to `higgs find` unchanged.

set -euo pipefail  # stop on the first error, on unset variables, and on failures in pipes

# Work from the project root (this script's folder), so .venv and data/ are found no
# matter which directory the script is started from.
cd "$(dirname "$0")"

if [[ ! -f .venv/bin/activate ]]; then
    echo "No .venv found. Set it up first: python -m venv .venv && .venv/bin/pip install -e '.[dev]'" >&2
    exit 1
fi
# shellcheck source=/dev/null  # the file only exists after setup, so shellcheck can't read it
source .venv/bin/activate

# `./run.sh web` starts the web page; anything else is a search for `higgs find`.
# exec replaces this shell with the command, so its exit code is the script's exit code.
if [[ "${1:-}" == "web" ]]; then
    shift
    exec higgs web "$@"
fi
if [[ "${1:-}" == "ask" ]]; then  # the AI agent in the terminal (higgs ask)
    shift
    exec higgs ask "$@"
fi
exec higgs find "$@"
