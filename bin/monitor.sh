#!/bin/zsh
# Monthly on the 1st at 09:07 (launchd: com.rachok.allin-signals.monitor).
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
cd "$(dirname "$0")/.." || exit 1
mkdir -p data/logs
{ echo "== $(date)"; caffeinate -is uv run allin monitor; } >> "data/logs/monitor-$(date +%F).log" 2>&1
