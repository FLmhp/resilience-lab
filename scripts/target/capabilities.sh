#!/bin/sh
# P07: read-only discovery of optional QNX diagnostic entry points.
# Present/absent is recorded; nothing is started and no permissions are
# inferred from a CLI being on PATH.
set -u

for name in pidin tracelogger traceprinter ham hamctrl; do
    path=$(command -v "$name" 2>/dev/null)
    rc=$?
    if [ "$rc" -eq 0 ]; then
        printf 'P07 tool=%s present=yes command_v_exit=%d path=%s\n' \
            "$name" "$rc" "$path"
    else
        printf 'P07 tool=%s present=no command_v_exit=%d path=\n' \
            "$name" "$rc"
    fi
done

printf 'P07 result=PASS\n'
exit 0
