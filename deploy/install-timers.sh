#!/usr/bin/env bash
# Install the two scheduled jobs as systemd *user* timers (no root needed):
#   higgs-nightly.timer   every night 02:30   deploy/nightly.sh
#   higgs-discover.timer  Sundays 01:00       deploy/weekly-discover.sh
# Run once: ./deploy/install-timers.sh   Undo: ./deploy/install-timers.sh --remove
# Check:   systemctl --user list-timers 'higgs-*'

set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"   # absolute project folder
UNITS="$HOME/.config/systemd/user"         # where systemd looks for user units

if [[ "${1:-}" == "--remove" ]]; then
    systemctl --user disable --now higgs-nightly.timer higgs-discover.timer || true
    rm -f "$UNITS"/higgs-nightly.{service,timer} "$UNITS"/higgs-discover.{service,timer}
    systemctl --user daemon-reload
    echo "Timers removed."
    exit 0
fi

mkdir -p "$UNITS" "$ROOT/data/logs"
for unit in higgs-nightly.service higgs-nightly.timer higgs-discover.service higgs-discover.timer; do
    # Put the real project path where the unit files say @ROOT@.
    sed "s|@ROOT@|$ROOT|g" "$ROOT/deploy/systemd/$unit" > "$UNITS/$unit"
done
systemctl --user daemon-reload
systemctl --user enable --now higgs-nightly.timer higgs-discover.timer
systemctl --user list-timers 'higgs-*' --no-pager  # print, don't wait in a pager
echo
echo "Installed. User timers run while you are logged in; to run them when logged out too:"
echo "  loginctl enable-linger $USER"
