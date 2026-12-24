#!/bin/sh
# Install prforge on the VM. Run as ubuntu from the repo checkout.
set -eu
ROOT="${PRFORGE_ROOT:-$HOME/prforge}"
cd "$ROOT"
mkdir -p data/logs data/site data/digest data/clones
python3 -m prforge.cli init
sudo install -m 644 ops/prforge-*.service ops/prforge-*.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now prforge-web.service
sudo systemctl enable --now prforge-pool.timer prforge-daily.timer prforge-monitor.timer prforge-analytics.timer
systemctl list-timers 'prforge*' --no-pager
