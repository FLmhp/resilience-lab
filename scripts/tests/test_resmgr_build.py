"""HOST_ONLY checks for the optional QNX resource-manager build wiring.

These tests inspect source text and the build allowlists only.  They never
compile, run or contact QNX, and they must not be cited as live evidence.
"""

import ast
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MAIN = ROOT / "target/resmgr/main.cpp"
HEADER = ROOT / "target/resmgr/protocol.hpp"
STATE = ROOT / "target/resmgr/sensor_state.hpp"
MAKEFILE = ROOT / "target/Makefile"
RESMGR_MK = ROOT / "target/resmgr.mk"
BUILD = ROOT / "scripts/rl_build.py"

API_SYMBOLS = (
    "dispatch_create(",
    "resmgr_attach(",
    "resmgr_detach(",
    "resmgr_connect_funcs_t",
    "resmgr_io_funcs_t",
    "_RESMGR_FLAG_DIR",
    "iofunc_func_init(",
    "iofunc_attr_init(",
    "iofunc_read_verify(",
    "iofunc_write_verify(",
    "iofunc_devctl_default(",
    "resmgr_msgread(",
    "dispatch_context_alloc(",
    "dispatch_block(",
    "dispatch_handler(",
    "_RESMGR_NPARTS(",
)


def _source(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _evaluate(node: ast.AST, values: dict[str, object]) -> object:
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        return values[node.id]
    if isinstance(node, ast.Tuple):
        result: list[object] = []
        for item in node.elts:
            if isinstance(item, ast.Starred):
                result.extend(_evaluate(item.value, values))
            else:
                result.append(_evaluate(item, values))
        return tuple(result)
    raise ValueError(f"unsupported constant expression: {type(node).__name__}")


def _module_constants(path: Path) -> dict[str, object]:
    """Resolve simple string/tuple assignments used by the build allowlists."""
    module = ast.parse(_source(path))
    values: dict[str, object] = {}
    for node in module.body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        target = node.targets[0]
        if not isinstance(target, ast.Name):
            continue
        try:
            values[target.id] = _evaluate(node.value, values)
        except (KeyError, ValueError):
            continue
    return values


class ResourceManagerSourceTests(unittest.TestCase):
    """The optional node must use the real API and stay outside the default build."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.main = _source(MAIN)
        cls.header = _source(HEADER)
        cls.state = _source(STATE)
        cls.makefile = _source(MAKEFILE)
        cls.resmgr_mk = _source(RESMGR_MK)

    def test_uses_the_real_qnx_resource_manager_api(self) -> None:
        for symbol in API_SYMBOLS:
            with self.subTest(symbol=symbol):
                self.assertIn(symbol, self.main)

    def test_nodes_and_modes_match_the_documented_contract(self) -> None:
        self.assertIn('"/dev/resiliencelab/sensor0"', self.header)
        self.assertIn('"/dev/resiliencelab/sensor0.ctl"', self.header)
        self.assertIn("S_IFCHR | 0644", self.main)
        self.assertIn("S_IFCHR | 0600", self.main)
        self.assertIn("S_IFDIR | 0755", self.main)
        self.assertIn("_DCMD_MISC", self.header)
        self.assertIn("__DIOF(", self.header)
        self.assertIn("DCMD_RL_SENSOR_STATUS", self.header)

    def test_record_width_matches_the_format_string(self) -> None:
        width = re.search(r"kRecordSize = (\d+);", self.header)
        self.assertIsNotNone(width)
        self.assertEqual(int(width.group(1)), 78)
        fields = re.search(
            r'"seq=%(\d+)llu ts_ns=%(\d+)llu speed_mm_s=%\+(\d+)d '
            r'status=%-(\d+)s\\n"',
            self.main,
        )
        self.assertIsNotNone(fields)
        seq, timestamp, speed, status = (int(value) for value in fields.groups())
        formatted = len("seq=") + seq + 1 + len("ts_ns=") + timestamp + 1
        formatted += len("speed_mm_s=") + speed + 1 + len("status=") + status + 1
        self.assertEqual(formatted, int(width.group(1)))

    def test_faults_and_lifetime_are_bounded(self) -> None:
        self.assertIn("kMaxFaultSeconds", self.header)
        self.assertIn("kHardMaxLifetimeSeconds", self.header)
        self.assertIn("kDefaultLifetimeSeconds", self.header)
        self.assertIn("timer_create(", self.main)
        self.assertIn("timer_delete(", self.main)
        self.assertIn("SIGTERM", self.main)
        self.assertIn("SIGINT", self.main)
        self.assertIn("resmgr_detach(", self.main)
        for seconds in re.findall(r"kMaxFaultSeconds = (\d+)", self.header):
            self.assertLessEqual(int(seconds), 60)
        for seconds in re.findall(r"kHardMaxLifetimeSeconds = (\d+)", self.header):
            self.assertLessEqual(int(seconds), 300)

    def test_privilege_failure_is_reported_without_a_file_fallback(self) -> None:
        self.assertIn("RESMGR_UNAVAILABLE reason=", self.main)
        self.assertIn("pathspace_denied", self.main)
        self.assertIn("EPERM", self.main)
        self.assertIn("EACCES", self.main)
        self.assertIn("kExitPathspace", self.main)
        self.assertNotIn("fopen(", self.main)
        self.assertNotIn("O_CREAT", self.main)
        self.assertNotIn("mkfifo(", self.main)

    def test_default_makefile_never_builds_the_resource_manager(self) -> None:
        self.assertNotIn("resmgr", self.makefile.lower())
        self.assertIn("$(RESMGR)", self.resmgr_mk)
        self.assertIn("rl-sensor-resmgr", self.resmgr_mk)

    def test_default_build_allowlists_exclude_the_resource_manager(self) -> None:
        values = _module_constants(BUILD)
        resmgr = values["RESMGR_ELF"]
        self.assertEqual(resmgr, "rl-sensor-resmgr")
        for name in ("PROBE_ELFS", "SERVICE_ELFS", "ELFS", "ARTIFACTS"):
            with self.subTest(name=name):
                self.assertNotIn(resmgr, values[name])
        self.assertEqual(values["RESMGR_ENV"], "RL_BUILD_RESMGR")

    def test_opt_in_build_is_the_only_resmgr_recording_path(self) -> None:
        source = _source(BUILD)
        self.assertIn("os.environ.get(RESMGR_ENV)", source)
        self.assertIn('env["MAKEFILES"] = RESMGR_MAKEFILE', source)
        self.assertIn('manifest["optional_files"]', source)
        self.assertIn("RESMGR_SOURCES", source)
        self.assertIn("target/resmgr.mk", source)
        self.assertIn("MAKEFILES", source)

    def test_optional_manifest_entry_is_guarded_by_the_env_switch(self) -> None:
        module = ast.parse(_source(BUILD))
        build = next(
            node
            for node in module.body
            if isinstance(node, ast.FunctionDef) and node.name == "build"
        )
        manifest = next(
            node
            for node in ast.walk(build)
            if isinstance(node, ast.Assign)
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == "manifest"
            and isinstance(node.value, ast.Dict)
        )
        files = next(
            value
            for key, value in zip(manifest.value.keys, manifest.value.values)
            if isinstance(key, ast.Constant) and key.value == "files"
        )
        self.assertIsInstance(files, ast.DictComp)
        self.assertIsInstance(files.generators[0].iter, ast.Name)
        self.assertEqual(files.generators[0].iter.id, "ARTIFACTS")

        guarded = False
        for node in ast.walk(build):
            if not isinstance(node, ast.If):
                continue
            if "resmgr" not in {
                name.id for name in ast.walk(node.test) if isinstance(name, ast.Name)
            }:
                continue
            for inner in ast.walk(node):
                if not isinstance(inner, ast.Assign):
                    continue
                target = inner.targets[0]
                if (
                    isinstance(target, ast.Subscript)
                    and isinstance(target.value, ast.Name)
                    and target.value.id == "manifest"
                    and isinstance(target.slice, ast.Constant)
                    and target.slice.value == "optional_files"
                ):
                    guarded = True
        self.assertTrue(guarded)


if __name__ == "__main__":
    unittest.main()
