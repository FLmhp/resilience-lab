#!/bin/sh
# P1-03 bounded QNX kernel-trace capture helper.
#
# Enables state (not events): start one bounded tracelogger capture from an
# account that already holds PROCMGR_AID_TRACE.  The intended least-privilege
# launch is a privileged parent that grants only that ability to a child that
# drops to the ordinary project account.  inherit is required because the
# script starts tracelogger as its own child:
#
#   on -u qnxuser -A trace,allow,all,inherit /bin/sh scripts/target/trace_session.sh \
#       -s 20 -k 16 -l c02
#
# This script never escalates privilege, never touches the kernel or boot
# image, refuses to run as root, and writes only below the project volume.
# A permission denial is reported as TRACE_UNAVAILABLE with the exact tool
# message; it is never replaced by application event data.
set -u

WORKROOT=/data/rl-volume/resiliencelab
TRACELOGGER=/system/bin/tracelogger
SECONDS_TO_LOG=10
BUFFERS=16
LABEL=session
OUTDIR=$WORKROOT/live/trace
EXIT_USAGE=2
EXIT_UNAVAILABLE=3

usage() {
    echo "usage: $0 [-s seconds 1-120] [-k buffers 1-64] [-l label] [-o outdir]" >&2
    exit "$EXIT_USAGE"
}

while [ $# -gt 0 ]; do
    case "$1" in
        -s) [ $# -ge 2 ] || usage; SECONDS_TO_LOG=$2; shift 2 ;;
        -k) [ $# -ge 2 ] || usage; BUFFERS=$2; shift 2 ;;
        -l) [ $# -ge 2 ] || usage; LABEL=$2; shift 2 ;;
        -o) [ $# -ge 2 ] || usage; OUTDIR=$2; shift 2 ;;
        *) usage ;;
    esac
done

case "$SECONDS_TO_LOG" in ''|*[!0-9]*) usage ;; esac
case "$BUFFERS" in ''|*[!0-9]*) usage ;; esac
[ "$SECONDS_TO_LOG" -ge 1 ] && [ "$SECONDS_TO_LOG" -le 120 ] || usage
[ "$BUFFERS" -ge 1 ] && [ "$BUFFERS" -le 64 ] || usage
case "$LABEL" in ''|*[!a-z0-9-]*) echo "trace_session: label must match [a-z0-9-]+" >&2; exit "$EXIT_USAGE" ;; esac
case "$OUTDIR" in "$WORKROOT"/*) ;; *) echo "trace_session: output must be below $WORKROOT" >&2; exit "$EXIT_USAGE" ;; esac
case "$OUTDIR" in *..*) echo "trace_session: output path must not contain .." >&2; exit "$EXIT_USAGE" ;; esac

uid=$(id -u 2>/dev/null)
if [ "$uid" = "0" ]; then
    echo "trace_session: refusing to run as root; launch it as the project account with only the trace ability" >&2
    exit "$EXIT_USAGE"
fi

if [ ! -x "$TRACELOGGER" ]; then
    echo "TRACE_UNAVAILABLE reason=tracelogger_missing path=$TRACELOGGER"
    exit "$EXIT_UNAVAILABLE"
fi

mkdir -p "$OUTDIR" || {
    echo "TRACE_UNAVAILABLE reason=output_unwritable path=$OUTDIR"
    exit "$EXIT_UNAVAILABLE"
}

FILE=$OUTDIR/rl-trace-$LABEL.kev
LOG=$OUTDIR/tracelogger-$LABEL.log
rm -f "$FILE" "$LOG" 2>/dev/null

"$TRACELOGGER" -s "$SECONDS_TO_LOG" -k "$BUFFERS" -b 256 -D 1 -n 0 -S 32M \
    -A RL_LABEL="$LABEL" -f "$FILE" > "$LOG" 2>&1
rc=$?
if [ "$rc" -ne 0 ]; then
    detail=$(tail -n 1 "$LOG" 2>/dev/null)
    echo "TRACE_UNAVAILABLE reason=tracelogger_failed exit=$rc detail=$detail"
    [ -s "$FILE" ] || rm -f "$FILE" 2>/dev/null
    exit "$EXIT_UNAVAILABLE"
fi

if [ ! -s "$FILE" ]; then
    echo "TRACE_UNAVAILABLE reason=empty_capture file=$FILE"
    rm -f "$FILE" 2>/dev/null
    exit "$EXIT_UNAVAILABLE"
fi

bytes=$(wc -c < "$FILE" | tr -d ' ')
echo "TRACE_CAPTURE file=$FILE bytes=$bytes seconds=$SECONDS_TO_LOG buffers=$BUFFERS log=$LOG"
exit 0
