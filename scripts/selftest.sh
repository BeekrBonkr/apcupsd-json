#!/bin/bash
# Stop apcupsd, run a UPS self-test via apctest, restart apcupsd, report result.
# Run as: sudo bash selftest.sh
#
# apctest only waits ~10 s for the test, which is often too short for a
# Back-UPS, so this script starts the test, waits longer, then asks the UPS
# for its stored last-test result before quitting.
set -u

WAIT=${1:-45}   # seconds to wait after starting the test
WORK=$(mktemp -d)
cd "$WORK"

restart() {
  echo
  echo "== Restarting apcupsd =="
  systemctl start apcupsd
  rm -rf "$WORK"
}
trap restart EXIT

echo "== Stopping apcupsd =="
systemctl stop apcupsd
sleep 2

echo "== Reading apctest menu =="
MENU=$(printf 'Q\n' | timeout 30 apctest 2>&1)
find_opt() { echo "$MENU" | grep -iE "^\s*[0-9]+\)\s+$1" | grep -oE '^\s*[0-9]+' | tr -d ' ' | head -1; }
RUN=$(find_opt 'Perform self-?test')
READ=$(find_opt 'Read last self-?test result')

if [ -z "$RUN" ] || [ -z "$READ" ]; then
  echo "Could not find self-test entries in the apctest menu. Aborting."
  echo "$MENU"
  exit 1
fi
for o in "$RUN" "$READ"; do
  if echo "$MENU" | grep -iE "^\s*${o}\)" | grep -qi kill; then
    echo "Option $o looks like kill power. Aborting."; exit 1
  fi
done
echo "Run self-test = option $RUN, read result = option $READ"

echo
echo "== Running self-test. Listen for the UPS relay click. =="
echo "   (then waiting ${WAIT}s before reading the stored result)"
(
  echo "$RUN"
  sleep "$WAIT"
  echo "$READ"
  sleep 2
  echo Q
) | timeout $((WAIT + 90)) apctest 2>&1 \
  | grep -vE '^\s*[0-9]+\)|^\s*Q\)|Please select|^\s*$|Select function' 

trap - EXIT
restart
sleep 8

echo
echo "== Post-test status =="
apcaccess status | grep -E '^(STATUS|SELFTEST|BCHARGE|TIMELEFT|BATTV|LOADPCT)'
echo
echo "SELFTEST meanings: OK = passed, BT = failed (battery weak), NG = failed (overload), NO = no test run"
