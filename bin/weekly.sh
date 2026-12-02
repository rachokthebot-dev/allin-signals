#!/bin/zsh
# Saturday 5pm job (launchd: com.rachok.allin-signals.weekly).
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
cd "$(dirname "$0")/.." || exit 1
mkdir -p data/logs
exec caffeinate -is uv run allin weekly >> "data/logs/weekly-$(date +%F).log" 2>&1
