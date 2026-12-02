#!/bin/zsh
# Hourly 23:00-06:00 (launchd: com.rachok.allin-signals.extract-night).
# Extracts newest transcribed episodes until the Claude usage window is spent, then rescores.
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
cd "$(dirname "$0")/.." || exit 1
mkdir -p data/logs
LOCK=data/extract-night.lock
if ! mkdir "$LOCK" 2>/dev/null; then
  pid=$(cat "$LOCK/pid" 2>/dev/null)
  if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then exit 0; fi   # previous run still going
  rm -rf "$LOCK"; mkdir "$LOCK" || exit 1                           # stale lock
fi
echo $$ > "$LOCK/pid"
trap 'rm -rf "$LOCK"' EXIT
LOG="data/logs/extract-night-$(date +%F).log"
{
  echo "== $(date) extract"
  caffeinate -is uv run allin extract recent
  echo "== $(date) score"
  uv run allin score
} >> "$LOG" 2>&1
