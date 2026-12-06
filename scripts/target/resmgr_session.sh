#!/bin/sh
# P2-02 client-side verification of a running rl-sensor-resmgr.
#
# Run this as the ordinary project account while the server was started by a
# privileged parent that granted only PROCMGR_AID_PATHSPACE:
#
#   on -u qnxuser -A pathspace,allow,all <release>/rl-sensor-resmgr -l 120
#   /bin/sh scripts/target/resmgr_session.sh -b <optional-build>/rl-sensor-resmgr
#
# This script never starts, stops or signals the server and never creates a
# file in place of the device node.  It checks the real pathname node with
# stat(), read() and the documented devctl and control interfaces, exercises
# the bounded self-expiring faults, and exits nonzero on the first failed
# check.  The server owns the node lifetime; the caller stops it.
set -u

NODE=/dev/resiliencelab/sensor0
CTL=/dev/resiliencelab/sensor0.ctl
BINARY=
FAILED=0

usage() {
    echo "usage: $0 -b /path/to/rl-sensor-resmgr" >&2
    exit 2
}

failed() {
    echo "RESMGR_CHECK result=FAIL check=$1 detail=$2"
    FAILED=1
}

while [ $# -gt 0 ]; do
    case "$1" in
        -b) [ $# -ge 2 ] || usage; BINARY=$2; shift 2 ;;
        *) usage ;;
    esac
done
[ -n "$BINARY" ] && [ -x "$BINARY" ] || usage

if [ ! -e "$NODE" ]; then
    echo "RESMGR_CHECK result=BLOCKED reason=node_missing node=$NODE"
    exit 4
fi

mode=$(stat -c '%a' "$NODE" 2>/dev/null)
owner=$(stat -c '%u' "$NODE" 2>/dev/null)
type=$(stat -c '%F' "$NODE" 2>/dev/null)
if [ "$type" = "character device" ] && [ "$mode" = "644" ]; then
    echo "RESMGR_CHECK result=PASS check=stat type=character mode=$mode uid=$owner"
else
    failed stat "type=$type mode=$mode uid=$owner"
fi
ctlmode=$(stat -c '%a' "$CTL" 2>/dev/null)
if [ "$ctlmode" = "600" ]; then
    echo "RESMGR_CHECK result=PASS check=ctl_stat mode=$ctlmode"
else
    failed ctl_stat "mode=$ctlmode"
fi

records=$("$BINARY" --read 3 "$NODE" 2>&1)
rc=$?
if [ "$rc" -eq 0 ] && [ "$(printf '%s\n' "$records" | grep -c '^seq=')" -eq 3 ]; then
    echo "RESMGR_CHECK result=PASS check=read records=3"
else
    failed read "exit=$rc detail=$records"
fi

query=$("$BINARY" --query "$NODE" 2>&1)
rc=$?
if [ "$rc" -eq 0 ] && printf '%s\n' "$query" | grep -q '^SENSOR status .* state=valid'; then
    echo "RESMGR_CHECK result=PASS check=devctl detail=$query"
else
    failed devctl "exit=$rc detail=$query"
fi

printf 'fault stale 5\n' > "$CTL" 2>/dev/null
rc=$?
if [ "$rc" -eq 0 ]; then
    first=$("$BINARY" --read 2 "$NODE" 2>&1)
    second=$("$BINARY" --read 2 "$NODE" 2>&1)
    ts1=$(printf '%s\n' "$first" | sed -n 's/.*ts_ns=\([0-9]*\).*/\1/p' | head -n 1)
    ts2=$(printf '%s\n' "$second" | sed -n 's/.*ts_ns=\([0-9]*\).*/\1/p' | head -n 1)
    if printf '%s\n' "$first$second" | grep -q 'status=stale' && [ -n "$ts1" ] && [ "$ts1" = "$ts2" ]; then
        echo "RESMGR_CHECK result=PASS check=fault_stale frozen_ts_ns=$ts1"
    else
        failed fault_stale "ts1=$ts1 ts2=$ts2"
    fi
else
    failed fault_stale "write_exit=$rc"
fi

sleep 6
expired=$("$BINARY" --query "$NODE" 2>&1)
if printf '%s\n' "$expired" | grep -q 'state=valid'; then
    echo "RESMGR_CHECK result=PASS check=fault_expired"
else
    failed fault_expired "detail=$expired"
fi

printf 'fault invalid 5\n' > "$CTL" 2>/dev/null
invalid=$("$BINARY" --read 1 "$NODE" 2>&1)
if printf '%s\n' "$invalid" | grep -q 'speed_mm_s=+0000000 status=invalid'; then
    echo "RESMGR_CHECK result=PASS check=fault_invalid"
else
    failed fault_invalid "detail=$invalid"
fi

printf 'fault anomaly 5\n' > "$CTL" 2>/dev/null
anomaly=$("$BINARY" --read 1 "$NODE" 2>&1)
speed=$(printf '%s\n' "$anomaly" | sed -n 's/.*speed_mm_s=+0*\([0-9]*\) .*/\1/p' | head -n 1)
speed=${speed:-0}
in_range=$(awk -v value="$speed" 'BEGIN { print (value >= 200000 && value <= 200999) ? 1 : 0 }')
if printf '%s\n' "$anomaly" | grep -q 'status=valid' && [ "$in_range" = "1" ]; then
    echo "RESMGR_CHECK result=PASS check=fault_anomaly speed_mm_s=$speed"
else
    failed fault_anomaly "speed=$speed detail=$anomaly"
fi

if printf 'fault stale 31\n' > "$CTL" 2>/dev/null; then
    failed fault_rejected "out_of_range_write_succeeded"
else
    echo "RESMGR_CHECK result=PASS check=fault_rejected max_seconds=30"
fi
printf 'clear\n' > "$CTL" 2>/dev/null || failed fault_clear "write_failed"

if [ "$FAILED" -eq 0 ]; then
    echo "RESMGR_CHECK result=PASS node=$NODE checks=9"
    exit 0
fi
echo "RESMGR_CHECK result=FAIL node=$NODE"
exit 5
