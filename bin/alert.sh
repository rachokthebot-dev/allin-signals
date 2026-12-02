#!/bin/zsh
# Hourly Thu evening–Sun (launchd: com.rachok.allin-signals.alert). Sends the alert when a new weekly episode lands.
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
cd "$(dirname "$0")/.." || exit 1
mkdir -p data/logs
LOCK=data/alert.lock
if ! mkdir "$LOCK" 2>/dev/null; then
  pid=$(cat "$LOCK/pid" 2>/dev/null)
  if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then exit 0; fi
  rm -rf "$LOCK"; mkdir "$LOCK" || exit 1
fi
echo $$ > "$LOCK/pid"
trap 'rm -rf "$LOCK"' EXIT
{ echo "== $(date)"; caffeinate -is uv run allin alert; } >> "data/logs/alert-$(date +%F).log" 2>&1
