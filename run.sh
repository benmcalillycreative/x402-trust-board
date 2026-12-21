#!/bin/bash
# One full cycle: crawl the catalog, probe everything, score, write the report.
# The schedule calls this; you can also run it by hand.
cd "$(dirname "$0")" || exit 1
[ -f ./settings.env ] && set -a && . ./settings.env && set +a
mkdir -p "${X402T_DATA_DIR:-$HOME/x402-trust-data}/logs"
# Never let two cycles overlap (a slow cycle could still be running when the next starts).
LOCK="${X402T_DATA_DIR:-$HOME/x402-trust-data}/.running"
if ! mkdir "$LOCK" 2>/dev/null; then
  # Clear a lock whose cycle is gone (a crash or a restart), or one older than 12 hours.
  HOLDER=$(cat "$LOCK/pid" 2>/dev/null)
  if { [ -n "$HOLDER" ] && ! kill -0 "$HOLDER" 2>/dev/null; } || [ -n "$(find "$LOCK" -maxdepth 0 -mmin +720 2>/dev/null)" ]; then
    rm -rf "$LOCK" && mkdir "$LOCK" || exit 0
  else
    exit 0
  fi
fi
echo $$ > "$LOCK/pid"
trap 'rm -rf "$LOCK" 2>/dev/null' EXIT
LOG="${X402T_DATA_DIR:-$HOME/x402-trust-data}/logs/$(date +%Y-%m-%d).log"
# Pick up new code first. If there is some, start over with the new run.sh.
if [ -z "${X402T_JUST_UPDATED:-}" ] && [ -x ./update.sh ]; then
  echo "=== $(date) update check ===" >> "$LOG"
  ./update.sh >> "$LOG" 2>&1
  if [ $? -eq 10 ]; then
    rm -rf "$LOCK" 2>/dev/null
    trap - EXIT
    X402T_JUST_UPDATED=1 exec /bin/bash ./run.sh
  fi
fi
# A hard limit on one cycle (default 5 hours), so a stuck step can never stop every later cycle.
# Python also skips optional steps once past X402T_CYCLE_SOFT_HOURS (default 3).
limit() {
  if command -v perl >/dev/null 2>&1; then perl -e 'alarm shift; exec @ARGV' "$1" "${@:2}"; else "${@:2}"; fi
}
MAX=$(( ${X402T_CYCLE_MAX_HOURS:-5} * 3600 ))
{
  echo "=== $(date) ==="
  limit "$MAX" /usr/bin/env python3 -m x402trust run
  RC=$?
  [ $RC -eq 0 ] || echo "cycle: x402trust run exited $RC (142 means it hit the ${X402T_CYCLE_MAX_HOURS:-5}h limit); publishing what's there"
  # Yesterday's history fingerprint, published with the board (fingerprint.py); capped at half an hour.
  limit 1800 /usr/bin/env python3 -m x402trust fingerprint || echo "fingerprint: didn't finish; it tries again next cycle"
  # Publish even after a failed step: the reports from the last good run beat a site that stops updating.
  ./publish.sh && echo "cycle: published $(date -u +%Y-%m-%dT%H:%MZ)"
  # Once a day, an encrypted copy of the database goes off-site (backup.py). After publishing, so it never
  # delays the board; capped at an hour.
  limit 3600 /usr/bin/env python3 -m x402trust backup || echo "backup: didn't finish; it tries again next cycle"
} >> "$LOG" 2>&1
