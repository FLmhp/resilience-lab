"""Render and summarise a QNX kernel trace file (``.kev``).

This is host-side tooling for the optional P1-03 kernel-trace capability.  It
runs the SDK's own ``traceprinter`` (never a reimplementation of the binary
format), then parses that text rendering into deterministic counters: trace
header metadata, event classes, scheduler transitions, IPC kernel calls,
per-CPU counts, the capture interval and dropped events.

A kernel trace is not an application event log.  Nothing here reads or writes
the frozen v1 ``events.ndjson`` stream, and a missing or denied capture is
reported as such instead of being replaced by application data.

Usage::

    python scripts/rl_trace.py --kev trace.kev --out artifacts/trace \
        --json artifacts/trace/summary.json

    python scripts/rl_trace.py --text rendered.txt --json summary.json

Exit codes: 0 success, 2 usage or parse failure, 3 traceprinter unavailable
or failed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

FORMAT = "t:%t CPU:%C %Z %z"
TRACEPRINTER_TIMEOUT_S = 600
PRINT_FORMAT = "traceprinter-text-v1"

# Class labels emitted by QNX 8.0 traceprinter for a fast-event capture.
CLASSES = frozenset(
    {
        "COMM",
        "CONTROL",
        "INTERRUPT",
        "KER_CALL",
        "KER_EXIT",
        "PROCESS",
        "SECURITY",
        "SYSTEM",
        "THREAD",
    }
)
# Kernel calls that carry interprocess communication.  Names are the
# traceprinter labels, which end in a slash and the call number.
IPC_PREFIXES = ("MSG_", "SND_", "REC_", "REPLY_", "CONNECT_", "SIGNAL_", "PULSE")

_HEADER_RE = re.compile(r"^\s*(TRACE_[A-Z0-9_]+)::\s?(.*)$")
_EVENT_RE = re.compile(r"^t:(?P<time>[0-9.]+)us CPU:(?P<cpu>\d+) (?P<rest>.*)$")
_DROP_RE = re.compile(r"dropped_events\s*=\s*(\d+)")
_VERSION_RE = re.compile(r"^TRACEPRINTER version (\S+)")


class TraceParseError(ValueError):
    """The rendering is empty, truncated or not a traceprinter output."""


def _event_name(token: str) -> str:
    """Return the event label from a token that may have parameters glued on."""
    return token.split(":", 1)[0]


def _us(text: str) -> int:
    """Convert traceprinter's dotted microsecond form to an integer."""
    return int(text.replace(".", ""))


def summarise(lines: Any) -> dict[str, Any]:
    """Summarise one traceprinter rendering.

    ``lines`` is any iterable of text lines.  The function streams input, so a
    full-size capture does not need to be loaded in memory.
    """
    header: dict[str, str] = {}
    traceprinter_version: str | None = None
    events_version: str | None = None
    in_events = False
    event_count = 0
    first_us: int | None = None
    last_us: int | None = None
    classes: Counter[str] = Counter()
    pairs: Counter[str] = Counter()
    thread_states: Counter[str] = Counter()
    ipc_calls: Counter[str] = Counter()
    cpu_counts: Counter[str] = Counter()
    dropped_buffers = 0
    dropped_events = 0
    unknown_classes: Counter[str] = Counter()
    unknown_lines = 0

    for raw in lines:
        line = raw.rstrip("\r\n")
        if not in_events:
            if traceprinter_version is None:
                match = _VERSION_RE.match(line)
                if match:
                    traceprinter_version = match.group(1)
                    continue
            if line.startswith(" -- KERNEL EVENTS --"):
                in_events = True
                continue
            match = _HEADER_RE.match(line)
            if match:
                header[match.group(1)] = match.group(2).strip()
            continue
        if not line.startswith("t:"):
            continue
        match = _EVENT_RE.match(line)
        if match is None:
            unknown_lines += 1
            continue
        timestamp = _us(match.group("time"))
        cpu = match.group("cpu")
        rest = match.group("rest").split()
        if not rest:
            unknown_lines += 1
            continue
        label = rest[0]
        name = _event_name(rest[1]) if len(rest) > 1 else ""
        event_count += 1
        if first_us is None:
            first_us = timestamp
        last_us = timestamp
        cpu_counts[cpu] += 1
        classes[label] += 1
        if label not in CLASSES:
            unknown_classes[label] += 1
        pairs[f"{label}:{name}"] += 1
        if label == "THREAD":
            thread_states[name] += 1
        elif label == "KER_CALL" and name.startswith(IPC_PREFIXES):
            ipc_calls[name] += 1
        elif label == "CONTROL" and name == "DROPPED":
            dropped_buffers += 1
            drop = _DROP_RE.search(line)
            if drop:
                dropped_events += int(drop.group(1))

    if event_count == 0 or first_us is None or last_us is None:
        raise TraceParseError(
            "no kernel events found; the file is empty, truncated or not a "
            "traceprinter rendering"
        )
    if traceprinter_version is None:
        raise TraceParseError("missing traceprinter version line")
    events_version = header.get("TRACE_VER_MAJOR")
    return {
        "format": PRINT_FORMAT,
        "traceprinter_version": traceprinter_version,
        "trace_file_version": events_version,
        "header": header,
        "event_count": event_count,
        "first_event_us": first_us,
        "last_event_us": last_us,
        "duration_us": last_us - first_us,
        "classes": dict(sorted(classes.items())),
        "scheduler": {
            "class": "THREAD",
            "events": classes.get("THREAD", 0),
            "states": dict(sorted(thread_states.items())),
        },
        "ipc": {
            "kernel_call_events": sum(ipc_calls.values()),
            "calls": dict(sorted(ipc_calls.items())),
        },
        "dropped": {
            "detected": dropped_buffers > 0,
            "buffers": dropped_buffers,
            "events": dropped_events,
        },
        "cpu": dict(sorted(cpu_counts.items())),
        "unknown_class_events": dict(sorted(unknown_classes.items())),
        "unparsed_event_lines": unknown_lines,
    }


def parse_file(path: Path) -> dict[str, Any]:
    """Summarise one traceprinter text file without loading it whole."""
    with path.open(encoding="utf-8", errors="replace") as source:
        return summarise(source)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def find_traceprinter() -> Path | None:
    """Locate the SDK's Windows traceprinter without a hard-coded user path."""
    sdk = os.environ.get("QNX_SDP_PATH")
    if not sdk:
        return None
    candidate = Path(sdk) / "host" / "win64" / "x86_64" / "usr" / "bin" / "traceprinter.exe"
    return candidate if candidate.is_file() else None


def render(kev: Path, output: Path, traceprinter: Path) -> int:
    """Run SDK traceprinter over ``kev``; return its native exit code."""
    output.parent.mkdir(parents=True, exist_ok=True)
    run = subprocess.run(
        [str(traceprinter), "-f", str(kev), "-o", str(output), "-p", FORMAT],
        capture_output=True,
        text=True,
        timeout=TRACEPRINTER_TIMEOUT_S,
        check=False,
    )
    if run.returncode != 0 or not output.is_file():
        detail = (run.stderr or run.stdout).strip().splitlines()
        raise TraceParseError(
            f"traceprinter exited {run.returncode}"
            + (f": {detail[-1]}" if detail else "")
        )
    return run.returncode


def _relative(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root).as_posix()
    except ValueError:
        return path.name


def build_receipt(
    kev: Path | None,
    text: Path,
    summary: dict[str, Any],
    root: Path,
    traceprinter: Path | None = None,
) -> dict[str, Any]:
    """Assemble the JSON receipt around one parsed rendering."""
    receipt: dict[str, Any] = {
        "kind": "KERNEL_TRACE",
        "tool": "rl_trace",
        "format": PRINT_FORMAT,
        "source_text": _relative(text, root),
        "source_text_bytes": text.stat().st_size,
        "source_text_sha256": _sha256(text),
        "summary": summary,
    }
    if kev is not None:
        receipt["source_kev"] = _relative(kev, root)
        receipt["source_kev_bytes"] = kev.stat().st_size
        receipt["source_kev_sha256"] = _sha256(kev)
    if traceprinter is not None:
        receipt["traceprinter"] = {
            "path": traceprinter.name,
            "exit_code": 0,
            "format": FORMAT,
        }
    return receipt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Render a QNX .kev with the SDK traceprinter and summarise it."
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--kev", type=Path, help="QNX kernel trace file to render")
    source.add_argument("--text", type=Path, help="existing traceprinter rendering")
    parser.add_argument("--out", type=Path, help="directory for the rendering")
    parser.add_argument("--json", type=Path, help="write the JSON receipt here")
    parser.add_argument("--traceprinter", type=Path, help="traceprinter executable")
    parser.add_argument(
        "--root",
        type=Path,
        default=Path.cwd(),
        help="project root for relative receipt paths (default: cwd)",
    )
    args = parser.parse_args(argv)
    root = args.root.resolve()
    traceprinter: Path | None = None
    text = args.text
    if args.kev is not None:
        if not args.kev.is_file():
            print(f"FAIL: kernel trace file not found: {args.kev}", file=sys.stderr)
            return 2
        traceprinter = args.traceprinter or find_traceprinter()
        if traceprinter is None or not traceprinter.is_file():
            print(
                "BLOCKED: traceprinter not found; set QNX_SDP_PATH or --traceprinter",
                file=sys.stderr,
            )
            return 3
        out_dir = args.out or args.kev.parent
        text = out_dir / (args.kev.stem + ".txt")
        try:
            render(args.kev, text, traceprinter)
        except (OSError, subprocess.SubprocessError, TraceParseError) as exc:
            print(f"FAIL: {exc}", file=sys.stderr)
            return 3
    try:
        summary = parse_file(text)
    except (OSError, TraceParseError) as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 2
    receipt = build_receipt(args.kev, text, summary, root, traceprinter)
    if args.json is not None:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(
            json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
    dropped = summary["dropped"]
    print(
        "PASS kernel_trace "
        f"events={summary['event_count']} "
        f"duration_us={summary['duration_us']} "
        f"scheduler_events={summary['scheduler']['events']} "
        f"ipc_kernel_calls={summary['ipc']['kernel_call_events']} "
        f"dropped_buffers={dropped['buffers']} "
        f"dropped_events={dropped['events']} "
        f"text={text}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
