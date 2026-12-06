"""HOST_ONLY tests for the kernel-trace text parser.

The fixture is a hand-written synthetic traceprinter rendering, clearly marked
SYNTHETIC.  It is not QNX evidence, no kernel trace is captured here and no
live guest is contacted.  The real capture and its receipt live under the P1
evidence directory and are parsed by the same code path.
"""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

import rl_trace

SYNTHETIC = """TRACEPRINTER version 1.02
TRACEPARSER LIBRARY version 1.02
 -- HEADER FILE INFORMATION -- 
       TRACE_DATE:: Sun Dec  6 17:40:38 2026
       TRACE_VER_MAJOR:: 2
       TRACE_VER_MINOR:: 01
  TRACE_CYCLES_PER_SEC:: 2419202000
         TRACE_CPU_NUM:: 2
     TRACE_SYSNAME:: QNX
       TRACE_FILE_NAME:: /data/rl-volume/resiliencelab/live/trace/SYNTHETIC.kev
TRACE_TRACELOGGER_ARGS:: /system/bin/tracelogger -s 5 -k 4 -A RL_LABEL=SYNTHETIC
 -- KERNEL EVENTS -- 
t:0.000.000us CPU:0 CONTROL TIME msb:0x00000001 lsb(offset):0x00000002
t:0.000.001us CPU:0 CONTROL BUFFER sequence = 1, num_events = 10

t:0.000.002us CPU:0 THREAD THRUNNING pid:1 tid:1 
t:0.000.003us CPU:1 THREAD THREADY pid:210000001 tid:2
t:0.000.004us CPU:1 THREAD THRECEIVE pid:210000001 tid:2
t:0.000.005us CPU:0 KER_CALL MSG_SENDV/11 coid:0x40000000 msg[0]:"" (0x00020100)
t:0.000.006us CPU:0 KER_CALL MSG_REPLYV/15 rcvid:0x00210010 status:0x800b0000
t:0.000.007us CPU:1 KER_CALL MSG_RECEIVEV/14
t:0.000.008us CPU:1 KER_CALL CONNECT_ATTACH/39 coid:0x40000001
t:0.000.009us CPU:0 KER_CALL TIMER_SETTIME/72
t:0.000.010us CPU:0 KER_EXIT MSG_SENDV/11 rc:0
t:0.000.011us CPU:1 COMM REPLY_MESSAGE tid:1 pid:210000001
t:0.000.012us CPU:1 INTERRUPT INT_DELIVERintr_id:0x80010000(2147549184)
t:0.000.013us CPU:0 SYSTEM SEND_IPI_64 target_cpu = 0, ipicmd = 0x000200
t:0.000.014us CPU:0 PROCESS PROCCREATE_NAME
                      ppid:0
                       pid:210000001
                      name:/data/rl-volume/resiliencelab/bin/SYNTHETIC-supervisor
t:0.000.015us CPU:1 CONTROL DROPPED dropped_events = 7
"""


class TraceSummaryTests(unittest.TestCase):
    """Counters must match the hand-kind fixture exactly."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.summary = rl_trace.summarise(SYNTHETIC.splitlines(keepends=True))

    def test_header_and_renderer_version(self) -> None:
        self.assertEqual(self.summary["traceprinter_version"], "1.02")
        self.assertEqual(self.summary["trace_file_version"], "2")
        self.assertEqual(self.summary["header"]["TRACE_CPU_NUM"], "2")
        self.assertEqual(self.summary["header"]["TRACE_SYSNAME"], "QNX")
        self.assertEqual(
            self.summary["header"]["TRACE_TRACELOGGER_ARGS"],
            "/system/bin/tracelogger -s 5 -k 4 -A RL_LABEL=SYNTHETIC",
        )

    def test_event_count_and_interval(self) -> None:
        self.assertEqual(self.summary["event_count"], 16)
        self.assertEqual(self.summary["first_event_us"], 0)
        self.assertEqual(self.summary["last_event_us"], 15)
        self.assertEqual(self.summary["duration_us"], 15)

    def test_class_counts(self) -> None:
        self.assertEqual(
            self.summary["classes"],
            {
                "COMM": 1,
                "CONTROL": 3,
                "INTERRUPT": 1,
                "KER_CALL": 5,
                "KER_EXIT": 1,
                "PROCESS": 1,
                "SYSTEM": 1,
                "THREAD": 3,
            },
        )

    def test_scheduler_states(self) -> None:
        scheduler = self.summary["scheduler"]
        self.assertEqual(scheduler["events"], 3)
        self.assertEqual(
            scheduler["states"],
            {"THREADY": 1, "THRECEIVE": 1, "THRUNNING": 1},
        )

    def test_ipc_kernel_calls_exclude_non_ipc_calls_and_exits(self) -> None:
        ipc = self.summary["ipc"]
        self.assertEqual(ipc["kernel_call_events"], 4)
        self.assertEqual(
            ipc["calls"],
            {
                "CONNECT_ATTACH/39": 1,
                "MSG_RECEIVEV/14": 1,
                "MSG_REPLYV/15": 1,
                "MSG_SENDV/11": 1,
            },
        )

    def test_dropped_events_are_summed_and_flagged(self) -> None:
        self.assertEqual(
            self.summary["dropped"],
            {"detected": True, "buffers": 1, "events": 7},
        )

    def test_cpu_split_and_clean_parse(self) -> None:
        self.assertEqual(self.summary["cpu"], {"0": 9, "1": 7})
        self.assertEqual(self.summary["unknown_class_events"], {})
        self.assertEqual(self.summary["unparsed_event_lines"], 0)

    def test_glued_event_parameter_is_not_a_class_name(self) -> None:
        self.assertEqual(self.summary["unknown_class_events"], {})
        self.assertEqual(
            self.summary["classes"]["INTERRUPT"], 1
        )


class TraceParseFailureTests(unittest.TestCase):
    """Empty or foreign text must fail closed instead of reporting zero events."""

    def test_empty_rendering_is_rejected(self) -> None:
        with self.assertRaises(rl_trace.TraceParseError):
            rl_trace.summarise(
                ["TRACEPRINTER version 1.02\n", " -- KERNEL EVENTS -- \n"]
            )

    def test_missing_renderer_version_is_rejected(self) -> None:
        text = [
            " -- KERNEL EVENTS -- \n",
            "t:0.000.001us CPU:0 THREAD THRUNNING pid:1 tid:1\n",
        ]
        with self.assertRaises(rl_trace.TraceParseError):
            rl_trace.summarise(text)

    def test_application_log_is_not_a_trace(self) -> None:
        text = [
            "TRACEPRINTER version 1.02\n",
            " -- KERNEL EVENTS -- \n",
            '{"event":"T02","run_id":"synthetic"}\n',
        ]
        with self.assertRaises(rl_trace.TraceParseError):
            rl_trace.summarise(text)


class TraceReceiptTests(unittest.TestCase):
    """The CLI receipt must carry hashes and refuse a missing input."""

    def test_text_receipt_written(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            source = root / "SYNTHETIC.txt"
            source.write_text(SYNTHETIC, encoding="utf-8")
            receipt_path = root / "receipt.json"
            code = rl_trace.main(
                [
                    "--text",
                    str(source),
                    "--json",
                    str(receipt_path),
                    "--root",
                    str(root),
                ]
            )
            self.assertEqual(code, 0)
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
            self.assertEqual(receipt["kind"], "KERNEL_TRACE")
            self.assertEqual(receipt["source_text"], "SYNTHETIC.txt")
            self.assertEqual(receipt["source_text_bytes"], source.stat().st_size)
            self.assertEqual(
                receipt["source_text_sha256"],
                hashlib.sha256(source.read_bytes()).hexdigest(),
            )
            self.assertEqual(receipt["summary"]["event_count"], 16)
            self.assertNotIn("source_kev", receipt)

    def test_missing_text_returns_parse_failure(self) -> None:
        code = rl_trace.main(["--text", "does-not-exist-SYNTHETIC.txt"])
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
