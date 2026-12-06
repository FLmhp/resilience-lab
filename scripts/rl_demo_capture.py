#!/usr/bin/env python3
"""Record crisp 1920x1080 dashboard clips for the ResilienceLab demo.

The dashboard is driven through Chrome's DevTools protocol exactly as a human
would: real controls, real Host API runs, real target evidence.  No app state
is injected.  Each clip is captured from a 1920x1080 physical screen region
with ffmpeg's Desktop Duplication grabber; there is no upscaling.

Outputs (git-ignored):
  artifacts/media/captures_v3/*.mp4
  artifacts/media/captures_v3/measurements/*.json
  artifacts/media/captures_v3/session.json

Prerequisites: the real Host API on 127.0.0.1:8000 and the built dashboard on
127.0.0.1:5173, plus the project `.venv` and ffmpeg on PATH.
"""

from __future__ import annotations

import argparse
import base64
import ctypes
import hashlib
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from ctypes import wintypes
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "artifacts" / "media" / "captures_v3"
MEAS = OUT / "measurements"
WORK = ROOT / "artifacts" / "media" / "work"
API = "http://127.0.0.1:8000"
UI = "http://127.0.0.1:5173"
VIDEO_W, VIDEO_H = 1920, 1080
FPS = 30
PROFILE = Path(tempfile.gettempdir()) / "rl-demo-capture-v3"
CHROME_CANDIDATES = (
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
    Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
)
TERMINAL_STATES = {"COMPLETED", "FAILED", "INVALID", "ERROR", "ABORTED"}
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")

USER32 = ctypes.windll.user32
USER32.SetProcessDPIAware()
ENUM_WINDOWS = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)


def log(message: str) -> None:
    print(f"[capture] {message}", flush=True)


def api_get(path: str, timeout: float = 15.0) -> Any:
    with urllib.request.urlopen(API + path, timeout=timeout) as response:
        return json.load(response)


def wait_until(predicate: Callable[[], Any], timeout: float, what: str, interval: float = 0.25) -> Any:
    deadline = time.monotonic() + timeout
    last: Any = None
    while time.monotonic() < deadline:
        try:
            last = predicate()
            if last:
                return last
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            pass
        time.sleep(interval)
    raise TimeoutError(f"timed out after {timeout:.0f}s waiting for {what}")


def ffprobe(path: Path) -> dict[str, Any]:
    raw = subprocess.check_output(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration:stream=codec_type,codec_name,width,height,r_frame_rate",
            "-of", "json", str(path),
        ],
        text=True,
    )
    data = json.loads(raw)
    out: dict[str, Any] = {"duration": float(data["format"]["duration"]), "path": str(path)}
    for stream in data.get("streams", []):
        if stream.get("codec_type") == "video":
            out.update(
                width=stream.get("width"),
                height=stream.get("height"),
                fps=stream.get("r_frame_rate"),
                codec=stream.get("codec_name"),
            )
    return out


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


# --------------------------------------------------------------------------- CDP


class CDPError(RuntimeError):
    pass


class CDP:
    """Small Chrome DevTools Protocol client (WebSocket, no third-party deps)."""

    def __init__(self, url: str, timeout: float = 30.0) -> None:
        from urllib.parse import urlparse

        parsed = urlparse(url)
        if parsed.scheme != "ws" or not parsed.hostname:
            raise CDPError(f"not a ws URL: {url}")
        self.sock = socket.create_connection((parsed.hostname, parsed.port or 80), timeout=timeout)
        self.sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        request = (
            f"GET {parsed.path} HTTP/1.1\r\n"
            f"Host: {parsed.hostname}:{parsed.port}\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(request.encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise CDPError("CDP closed during handshake")
            head += chunk
        status = head.split(b"\r\n", 1)[0].decode("latin-1")
        if "101" not in status:
            raise CDPError(f"CDP handshake failed: {status}")
        self._id = 0
        self._buffer = b""
        if b"\r\n\r\n" in head:
            self._buffer = head.split(b"\r\n\r\n", 1)[1]

    def _read_exact(self, count: int) -> bytes:
        data = self._buffer
        self._buffer = b""
        while len(data) < count:
            chunk = self.sock.recv(count - len(data))
            if not chunk:
                raise CDPError("CDP socket closed")
            data += chunk
        if len(data) > count:
            self._buffer = data[count:]
            data = data[:count]
        return data

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        header = bytearray([0x80 | opcode])
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header += struct.pack("!H", length)
        else:
            header.append(0x80 | 127)
            header += struct.pack("!Q", length)
        mask = os.urandom(4)
        header += mask
        masked = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def _recv_frame(self) -> tuple[bool, int, bytes]:
        first, second = self._read_exact(2)
        fin = bool(first & 0x80)
        opcode = first & 0x0F
        length = second & 0x7F
        if length == 126:
            length = struct.unpack("!H", self._read_exact(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", self._read_exact(8))[0]
        masked = bool(second & 0x80)
        mask = self._read_exact(4) if masked else b""
        payload = self._read_exact(length)
        if masked:
            payload = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
        return fin, opcode, payload

    def _recv_message(self) -> str:
        chunks: list[bytes] = []
        while True:
            fin, opcode, payload = self._recv_frame()
            if opcode == 0x9:  # ping
                self._send_frame(0xA, payload)
                continue
            if opcode == 0x8:
                raise CDPError("CDP closed")
            if opcode in (0x1, 0x0):
                chunks.append(payload)
                if fin:
                    return b"".join(chunks).decode("utf-8", "replace")

    def call(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self._id += 1
        message_id = self._id
        self._send_frame(0x1, json.dumps({"id": message_id, "method": method, "params": params or {}}).encode())
        while True:
            message = json.loads(self._recv_message())
            if message.get("id") == message_id:
                if "error" in message:
                    raise CDPError(f"{method}: {message['error']}")
                return message.get("result", {})

    def js(self, expression: str) -> Any:
        result = self.call(
            "Runtime.evaluate",
            {"expression": expression, "returnByValue": True, "awaitPromise": True},
        )
        if result.get("exceptionDetails"):
            text = result["exceptionDetails"].get("text", "page exception")
            raise CDPError(f"{text}: {result['exceptionDetails'].get('exception', {}).get('description', '')}")
        value = result.get("result", {})
        return value.get("value")

    def close(self) -> None:
        try:
            self._send_frame(0x8, b"")
        except Exception:
            pass
        try:
            self.sock.close()
        except Exception:
            pass


# ------------------------------------------------------------------- Chrome window


def _window_rect(hwnd: int) -> tuple[int, int, int, int]:
    rect = wintypes.RECT()
    USER32.GetWindowRect(hwnd, ctypes.byref(rect))
    return rect.left, rect.top, rect.right, rect.bottom


def _find_window(pid: int, title: str = "ResilienceLab") -> int | None:
    found: list[tuple[int, int, str]] = []

    def callback(hwnd: int, _: int) -> bool:
        window_pid = wintypes.DWORD()
        USER32.GetWindowThreadProcessId(hwnd, ctypes.byref(window_pid))
        if window_pid.value != pid or not USER32.IsWindowVisible(hwnd):
            return True
        buffer = ctypes.create_unicode_buffer(256)
        USER32.GetWindowTextW(hwnd, buffer, 256)
        if title.lower() in buffer.value.lower():
            left, top, right, bottom = _window_rect(hwnd)
            found.append((right - left, bottom - top, hwnd))  # type: ignore[arg-type]
        return True

    USER32.EnumWindows(ENUM_WINDOWS(callback), 0)
    if not found:
        return None
    return max(found, key=lambda item: item[0] * item[1])[2]


def _find_window_by_title(title: str) -> int | None:
    found: list[tuple[int, int, int]] = []

    def callback(hwnd: int, _: int) -> bool:
        if not USER32.IsWindowVisible(hwnd):
            return True
        buffer = ctypes.create_unicode_buffer(256)
        USER32.GetWindowTextW(hwnd, buffer, 256)
        if title.lower() in buffer.value.lower():
            left, top, right, bottom = _window_rect(hwnd)
            found.append((right - left, bottom - top, hwnd))
        return True

    USER32.EnumWindows(ENUM_WINDOWS(callback), 0)
    if not found:
        return None
    return max(found, key=lambda item: item[0] * item[1])[2]


def _find_render_widget(hwnd: int) -> int | None:
    found: list[int] = []

    def callback(child: int, _: int) -> bool:
        class_name = ctypes.create_unicode_buffer(128)
        USER32.GetClassNameW(child, class_name, 128)
        if "Chrome_RenderWidgetHostHWND" in class_name.value and USER32.IsWindowVisible(child):
            found.append(child)
        return True

    USER32.EnumChildWindows(hwnd, ENUM_WINDOWS(callback), 0)
    return found[0] if found else None


def _foreground(hwnd: int) -> bool:
    if USER32.GetForegroundWindow() == hwnd:
        return True
    USER32.ShowWindow(hwnd, 9)  # SW_RESTORE
    USER32.BringWindowToTop(hwnd)
    USER32.SetForegroundWindow(hwnd)
    if USER32.GetForegroundWindow() == hwnd:
        return True
    # Attach to the current foreground thread so Windows permits the switch.
    target = USER32.GetForegroundWindow()
    target_pid = wintypes.DWORD()
    target_thread = USER32.GetWindowThreadProcessId(target, ctypes.byref(target_pid))
    current_thread = ctypes.windll.kernel32.GetCurrentThreadId()
    attached = False
    try:
        attached = bool(USER32.AttachThreadInput(current_thread, target_thread, True))
        USER32.SetForegroundWindow(hwnd)
        USER32.BringWindowToTop(hwnd)
    finally:
        if attached:
            USER32.AttachThreadInput(current_thread, target_thread, False)
    return USER32.GetForegroundWindow() == hwnd


def align_chrome_window(pid: int) -> dict[str, Any]:
    hwnd = wait_until(lambda: _find_window(pid), 20, "Chrome window")
    render = wait_until(lambda: _find_render_widget(hwnd), 20, "Chrome render widget")
    for _ in range(8):
        left, top, right, bottom = _window_rect(hwnd)
        rleft, rtop, rright, rbottom = _window_rect(render)
        rw, rh = rright - rleft, rbottom - rtop
        if (rw, rh, rleft, rtop) == (VIDEO_W, VIDEO_H, 0, 0):
            break
        width = right - left + (VIDEO_W - rw)
        height = bottom - top + (VIDEO_H - rh)
        x = left - rleft
        y = top - rtop
        USER32.SetWindowPos(hwnd, 0, x, y, width, height, 0x0040)  # SWP_SHOWWINDOW
        time.sleep(0.35)
    # One final exact pass; Chrome can round the frame size by one pixel.
    for _ in range(6):
        rleft, rtop, rright, rbottom = _window_rect(render)
        if (rright - rleft, rbottom - rtop, rleft, rtop) == (VIDEO_W, VIDEO_H, 0, 0):
            break
        left, top, right, bottom = _window_rect(hwnd)
        dx, dy = -rleft, -rtop
        USER32.SetWindowPos(
            hwnd, 0, left + dx, top + dy,
            right - left + (VIDEO_W - (rright - rleft)),
            bottom - top + (VIDEO_H - (rbottom - rtop)),
            0x0040,
        )
        time.sleep(0.25)
    if not _foreground(hwnd):
        raise RuntimeError("could not bring the Chrome window to the foreground")
    left, top, right, bottom = _window_rect(hwnd)
    rleft, rtop, rright, rbottom = _window_rect(render)
    return {
        "pid": pid,
        "hwnd": hwnd,
        "render_hwnd": render,
        "window_rect": [left, top, right, bottom],
        "render_rect": [rleft, rtop, rright, rbottom],
        "content_size": [rright - rleft, rbottom - rtop],
        "force_foreground": _foreground(hwnd),
    }


def chrome_executable() -> Path:
    for candidate in CHROME_CANDIDATES:
        if candidate.is_file():
            return candidate
    found = shutil.which("chrome") or shutil.which("google-chrome")
    if not found:
        raise RuntimeError("Google Chrome was not found")
    return Path(found)


def dashboard_page(port: int = 9222) -> dict[str, Any]:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=2) as response:
        pages = json.load(response)
    for page in pages:
        if page.get("type") == "page" and "127.0.0.1:5173" in page.get("url", ""):
            return page
    raise RuntimeError(f"no dashboard page on CDP port {port}")


def launch_chrome(port: int = 9222) -> subprocess.Popen[bytes]:
    PROFILE.mkdir(parents=True, exist_ok=True)
    args = [
        str(chrome_executable()),
        f"--app={UI}/#/scenarios",
        f"--user-data-dir={PROFILE}",
        "--window-size=1440,810",
        "--window-position=0,0",
        "--force-device-scale-factor=1.3333",
        f"--remote-debugging-port={port}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-features=Translate,TranslateUI,MediaRouter",
        "--disable-translate",
        "--lang=en-US",
        "--accept-lang=en-US",
        "--disable-session-crashed-bubble",
        "--hide-crash-restore-bubble",
        "--disable-backgrounding-occluded-windows",
        "--disable-renderer-backgrounding",
    ]
    process = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    wait_until(lambda: _probe_cdp(port), 30, "Chrome CDP")
    wait_until(lambda: _find_window(process.pid), 30, "Chrome window")
    return process


def _probe_cdp(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1):
            return True
    except Exception:
        return False


# ------------------------------------------------------------------------- Recorder


class Recorder:
    def __init__(self) -> None:
        if not shutil.which("ffmpeg"):
            raise RuntimeError("ffmpeg is not on PATH")
        self.process: subprocess.Popen[bytes] | None = None
        self.path: Path | None = None

    def start(self, path: Path) -> None:
        if self.process is not None:
            raise RuntimeError("recorder already running")
        if path.exists():
            path.unlink()
        command = [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi",
            "-i", f"ddagrab=output_idx=0:framerate={FPS}:video_size={VIDEO_W}x{VIDEO_H}:offset_x=0:offset_y=0",
            "-vf", "hwdownload,format=bgra,format=yuv420p",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "12",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-an",
            str(path),
        ]
        log("ffmpeg " + " ".join(command[-6:]))
        self.process = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE
        )
        self.path = path
        time.sleep(0.9)
        if self.process.poll() is not None:
            error = self.process.stderr.read().decode("utf-8", "replace") if self.process.stderr else ""
            raise RuntimeError(f"ffmpeg stopped immediately: {error[-800:]}")

    def stop(self) -> dict[str, Any]:
        if self.process is None or self.path is None:
            raise RuntimeError("recorder is not running")
        process, path = self.process, self.path
        try:
            assert process.stdin is not None
            process.stdin.write(b"q\n")
            process.stdin.flush()
            process.stdin.close()
            return_code = process.wait(timeout=20)
        except subprocess.TimeoutExpired:
            process.terminate()
            return_code = process.wait(timeout=10)
        finally:
            self.process = None
        stderr = process.stderr.read().decode("utf-8", "replace") if process.stderr else ""
        if return_code != 0:
            raise RuntimeError(f"ffmpeg exit {return_code}: {stderr[-800:]}")
        if not path.exists() or path.stat().st_size < 10_000:
            raise RuntimeError(f"ffmpeg produced no usable clip: {path}")
        info = ffprobe(path)
        if (info.get("width"), info.get("height")) != (VIDEO_W, VIDEO_H):
            raise RuntimeError(f"wrong clip size: {info}")
        info["sha256"] = sha256(path)
        info["fps"] = info.get("fps")
        log(f"clip {path.name}: {info['duration']:.2f}s {info['width']}x{info['height']} @ {info['fps']}")
        return info


# ---------------------------------------------------------------------------- UI


class Ui:
    def __init__(self, cdp: CDP) -> None:
        self.cdp = cdp

    def js(self, expression: str) -> Any:
        return self.cdp.js(expression)

    def wait_js(self, expression: str, timeout: float = 30.0, interval: float = 0.2) -> Any:
        return wait_until(lambda: self.js(expression), timeout, expression[:80], interval)

    def wait_text(self, text: str, timeout: float = 30.0) -> None:
        quoted = json.dumps(text)
        self.wait_js(f"document.body && document.body.innerText.includes({quoted})", timeout)

    def goto(self, fragment: str) -> None:
        self.js(f"location.hash = {json.dumps(fragment)}")
        time.sleep(0.35)

    def click_text(self, text: str, selector: str = "button,a,label") -> bool:
        quoted = json.dumps(text)
        return bool(
            self.js(
                f"""(() => {{
                  const nodes = [...document.querySelectorAll({json.dumps(selector)})];
                  const target = nodes.find((node) => node.textContent.trim().includes({quoted}));
                  if (!target) return false;
                  target.scrollIntoView({{block: 'center'}});
                  target.click();
                  return true;
                }})()"""
            )
        )

    def select_scenario(self, scenario: str) -> None:
        quoted = json.dumps(scenario)
        result = self.js(
            f"""(() => {{
              const input = document.querySelector('input[name="scenario"][value=' + {quoted} + ']');
              if (!input) return 'missing';
              if (input.disabled) return 'disabled';
              const label = input.closest('label') || input;
              label.click();
              return input.checked ? 'checked' : 'unchecked';
            }})()"""
        )
        if result == "missing":
            raise RuntimeError(f"scenario {scenario!r} is not listed (capability disabled?)")
        self.wait_js(
            f"document.querySelector('input[name=\"scenario\"][value={json.dumps(scenario)}]')?.checked === true",
            10,
        )

    def set_mode(self, mode: str) -> None:
        quoted = json.dumps(mode)
        result = self.js(
            f"""(() => {{
              const input = document.querySelector('input[name="mode"][value=' + {quoted} + ']');
              if (!input) return 'missing';
              const label = input.closest('label') || input;
              label.click();
              return input.checked ? 'checked' : 'unchecked';
            }})()"""
        )
        if result == "missing":
            raise RuntimeError(f"mode {mode!r} is not available")
        self.wait_js(
            f"document.querySelector('input[name=\"mode\"][value={json.dumps(mode)}]')?.checked === true",
            10,
        )

    def start_run(self) -> str:
        clicked = self.js(
            """(() => {
              const button = [...document.querySelectorAll('button')].find(
                (node) => node.textContent.includes('Start run')
              );
              if (!button) return 'missing';
              if (button.disabled) return 'disabled';
              button.scrollIntoView({block: 'center'});
              button.click();
              return 'clicked';
            })()"""
        )
        if clicked != "clicked":
            raise RuntimeError(f"Start run is {clicked}")
        run_id = wait_until(
            lambda: (UUID_RE.search(str(self.js("location.hash"))) or [None])[0],
            25,
            "run navigation",
        )
        return str(run_id)

    def scroll_to_y(self, target: float, duration_ms: int = 1400) -> None:
        expression = f"""(async () => {{
          const start = window.scrollY;
          const delta = {float(target)} - start;
          const t0 = performance.now();
          const duration = {int(duration_ms)};
          await new Promise((resolve) => {{
            function step(now) {{
              const p = Math.min(1, (now - t0) / duration);
              const eased = p < 0.5 ? 2 * p * p : 1 - Math.pow(-2 * p + 2, 2) / 2;
              window.scrollTo(0, start + delta * eased);
              if (p < 1) requestAnimationFrame(step); else resolve();
            }}
            requestAnimationFrame(step);
          }});
          return window.scrollY;
        }})()"""
        self.js(expression)

    def scroll_to_heading(self, heading: str, duration_ms: int = 1500, offset: int = 84) -> bool:
        quoted = json.dumps(heading)
        target = self.js(
            f"""(() => {{
              const nodes = [...document.querySelectorAll('h2,h3,.panel__title,.timeline')];
              const node = nodes.find((item) => item.textContent.trim().startsWith({quoted}));
              if (!node) return null;
              return Math.max(0, node.getBoundingClientRect().top + window.scrollY - {offset});
            }})()"""
        )
        if target is None:
            return False
        self.scroll_to_y(float(target), duration_ms)
        return True

    def scroll_to_timeline(self) -> bool:
        target = self.js(
            """(() => {
              const node = document.querySelector('.timeline');
              if (!node) return null;
              return Math.max(0, node.getBoundingClientRect().top + window.scrollY - 24);
            })()"""
        )
        if target is None:
            return False
        self.scroll_to_y(float(target), 1000)
        return True

    def measure_timeline(self) -> dict[str, Any]:
        return self.js(
            r"""(() => {
              const timeline = document.querySelector('.timeline');
              if (!timeline) return {present: false};
              const base = timeline.getBoundingClientRect();
              const tolerance = 0.5;
              const violations = [];
              const nodes = [...timeline.querySelectorAll('*')];
              let checked = 0;
              for (const node of nodes) {
                const style = getComputedStyle(node);
                if (style.display === 'none' || style.visibility === 'hidden') continue;
                const rect = node.getBoundingClientRect();
                if (rect.width <= 0 || rect.height <= 0) continue;
                checked += 1;
                const over = {
                  left: Math.max(0, base.left - rect.left),
                  top: Math.max(0, base.top - rect.top),
                  right: Math.max(0, rect.right - base.right),
                  bottom: Math.max(0, rect.bottom - base.bottom)
                };
                if (Math.max(over.left, over.top, over.right, over.bottom) > tolerance) {
                  violations.push({
                    tag: node.tagName.toLowerCase(),
                    cls: String(node.className || '').slice(0, 120),
                    text: (node.textContent || '').trim().slice(0, 80),
                    rect: [rect.left, rect.top, rect.right, rect.bottom],
                    overflow: over
                  });
                }
              }
              return {
                present: true,
                tolerance_px: tolerance,
                timeline_rect: [base.left, base.top, base.right, base.bottom],
                descendants_checked: checked,
                violations
              };
            })()"""
        )

    def run_state(self, run_id: str) -> dict[str, Any]:
        return api_get(f"/api/v1/runs/{run_id}")

    def wait_terminal_run(self, run_id: str, timeout: float = 120.0) -> dict[str, Any]:
        def terminal() -> dict[str, Any] | None:
            record = self.run_state(run_id)
            return record if record.get("state") in TERMINAL_STATES else None

        return wait_until(terminal, timeout, f"run {run_id} terminal state", 0.5)

    def wait_report(self, run_id: str, timeout: float = 90.0) -> None:
        def ready() -> bool:
            try:
                api_get(f"/api/v1/runs/{run_id}/report?format=json")
                return True
            except urllib.error.HTTPError as error:
                if error.code in (404, 409, 425):
                    return False
                raise

        wait_until(ready, timeout, f"report {run_id}", 0.5)


# ------------------------------------------------------------------------ Capture


class Capture:
    def __init__(self, keep_chrome: bool = False) -> None:
        OUT.mkdir(parents=True, exist_ok=True)
        MEAS.mkdir(parents=True, exist_ok=True)
        self.keep_chrome = keep_chrome
        self.chrome: subprocess.Popen[bytes] | None = None
        self.window: dict[str, Any] = {}
        self.cdp: CDP | None = None
        self.ui: Ui | None = None
        self.recorder = Recorder()
        self.clips: list[dict[str, Any]] = []
        self.measurements: list[dict[str, Any]] = []
        self.runs: dict[str, Any] = {}
        self.report: dict[str, Any] = {
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "api": API,
            "ui": UI,
            "capture": {
                "method": "ffmpeg ddagrab (Desktop Duplication API), exact 1920x1080 physical region",
                "fps": FPS,
                "codec": "libx264 crf 12 veryfast, yuv420p",
                "chrome": str(chrome_executable()),
                "chrome_flags": "--app, --force-device-scale-factor=1.3333, 1440x810 CSS viewport",
                "profile": str(PROFILE),
            },
        }
        existing = OUT / "session.json"
        if existing.exists():
            try:
                old = json.loads(existing.read_text(encoding="utf-8"))
                self.report.update(old)
                self.clips = list(old.get("clips") or [])
                self.measurements = list(old.get("measurements") or [])
                self.runs = dict(old.get("runs") or {})
            except (OSError, ValueError):
                pass

    # -- lifecycle ---------------------------------------------------------
    def setup(self) -> None:
        try:
            page = dashboard_page()
            log("attaching to existing dashboard Chrome on CDP 9222")
            pid = self._pid_from_page(page)
        except Exception:
            log("launching Chrome")
            self.chrome = launch_chrome()
            pid = self.chrome.pid
            page = dashboard_page()
        self.window = align_chrome_window(pid)
        log(f"window {self.window['window_rect']} content {self.window['content_size']} at {self.window['render_rect'][:2]}")
        if self.window["content_size"] != [VIDEO_W, VIDEO_H] or self.window["render_rect"][:2] != [0, 0]:
            raise RuntimeError(f"content is not 1920x1080 at 0,0: {self.window}")
        self.cdp = CDP(str(page["webSocketDebuggerUrl"]))
        self.ui = Ui(self.cdp)
        self.report["window"] = self.window
        self.report["viewport"] = self.ui.js(
            "({innerWidth, innerHeight, devicePixelRatio, screenX, screenY, outerWidth, outerHeight})"
        )
        self.ui.goto("#/scenarios")
        self.ui.wait_text("Available scenarios", 30)
        health = api_get("/api/v1/health")
        if health.get("data_mode") != "live" or health.get("target", {}).get("state") != "CONNECTED":
            raise RuntimeError(f"host is not live/connected: {health}")
        self.report["health"] = health

    @staticmethod
    def _pid_from_page(page: dict[str, Any]) -> int:
        # The listener PID is the Chrome process that owns the debug port.
        out = subprocess.check_output(["netstat", "-ano"], text=True, errors="replace")
        for line in out.splitlines():
            if ":9222" in line and "LISTENING" in line:
                return int(line.split()[-1])
        raise RuntimeError("cannot find the Chrome pid for CDP 9222")

    def close(self) -> None:
        if self.cdp:
            self.cdp.close()
            self.cdp = None
        if self.recorder.process is not None:
            try:
                self.recorder.stop()
            except Exception:
                pass
        if self.chrome and not self.keep_chrome:
            subprocess.run(["taskkill", "/PID", str(self.chrome.pid), "/T", "/F"], capture_output=True)
            self.chrome = None

    def save(self) -> None:
        self.report["clips"] = self.clips
        self.report["measurements"] = self.measurements
        self.report["runs"] = self.runs
        path = OUT / "session.json"
        path.write_text(json.dumps(self.report, indent=2), encoding="utf-8")
        log(f"wrote {path}")

    # -- helpers -----------------------------------------------------------
    def _require_ui(self) -> Ui:
        if self.ui is None:
            raise RuntimeError("UI is not set up")
        return self.ui

    def _record(self, name: str, action: Callable[[], None], hold: float = 4.0, pre: Callable[[], None] | None = None) -> dict[str, Any]:
        if pre:
            pre()
        if not _foreground(self.window["hwnd"]):
            raise RuntimeError("Chrome is not in the foreground; refusing to record another window")
        if self.ui.js("window.scrollY") is None:
            raise RuntimeError("page is not responsive")
        path = OUT / f"{name}.mp4"
        self.recorder.start(path)
        try:
            time.sleep(1.0)
            action()
            time.sleep(hold)
        finally:
            info = self.recorder.stop()
        info["name"] = name
        self.clips = [clip for clip in self.clips if clip.get("name") != name]
        self.clips.append(info)
        return info

    def _measure(self, name: str, require: bool = True, phase: str = "check") -> dict[str, Any]:
        ui = self._require_ui()
        measurement = ui.measure_timeline()
        measurement.update(
            {
                "clip": name,
                "url": ui.js("location.href"),
                "scrollY": ui.js("window.scrollY"),
                "viewport": ui.js("({innerWidth, innerHeight, devicePixelRatio})"),
            }
        )
        measurement["pass"] = bool(measurement.get("present")) and not measurement.get("violations")
        measurement["phase"] = phase
        path = MEAS / f"{name}.{phase}.timeline.json"
        latest = MEAS / f"{name}.timeline.json"
        payload = json.dumps(measurement, indent=2)
        path.write_text(payload, encoding="utf-8")
        latest.write_text(payload, encoding="utf-8")
        self.measurements = [
            item for item in self.measurements
            if not (item.get("clip") == name and item.get("phase") == phase)
        ]
        self.measurements.append({"clip": name, "phase": phase, "path": str(path.relative_to(ROOT)), **measurement})
        log(
            f"timeline check {name} [{phase}]: pass={measurement['pass']} "
            f"checked={measurement.get('descendants_checked')} violations={len(measurement.get('violations', []))}"
        )
        if require and not measurement["pass"]:
            raise RuntimeError(f"timeline containment check failed for {name}: {path}")
        return measurement

    def _start_run(self, mode: str, name: str, scenario: str = "fusion-crash") -> str:
        ui = self._require_ui()
        ui.goto("#/scenarios")
        ui.wait_text("Available scenarios", 30)
        ui.wait_text("Start run", 30)
        ui.js("window.scrollTo(0, 0)")
        time.sleep(0.4)
        ui.select_scenario("baseline")
        time.sleep(0.5)
        ui.set_mode(mode)
        time.sleep(0.6)
        ui.js("window.scrollTo(0, 0)")
        time.sleep(0.5)
        run_holder: dict[str, str] = {}

        def action() -> None:
            time.sleep(0.8)
            ui.select_scenario(scenario)
            time.sleep(1.2)
            ui.set_mode(mode)
            time.sleep(1.0)
            run_holder["run_id"] = ui.start_run()
            time.sleep(0.8)

        info = self._record(name, action, hold=3.5)
        run_id = run_holder.get("run_id")
        if not run_id:
            raise RuntimeError("run did not start")
        info["run_id"] = run_id
        log(f"run {run_id} started ({mode})")
        return run_id

    # -- clips -------------------------------------------------------------
    def trim_start(self, raw_name: str, seconds: float = 4.77) -> dict[str, Any]:
        """Cut the start clip before the run page's start-time snapshot."""
        raw = OUT / f"{raw_name}.mp4"
        if not raw.exists():
            raise RuntimeError(f"missing raw start clip: {raw}")
        clean = OUT / f"{raw_name}_clean.mp4"
        command = [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-t", f"{seconds:.2f}", "-i", str(raw),
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "12",
            "-pix_fmt", "yuv420p", "-an", str(clean),
        ]
        subprocess.run(command, check=True)
        info = ffprobe(clean)
        raw_info = next((clip for clip in self.clips if clip.get("name") == raw_name), {})
        info.update(name=clean.stem, trimmed_from=raw.name, trim_seconds=seconds,
                    sha256=sha256(clean), run_id=raw_info.get("run_id"))
        self.clips = [clip for clip in self.clips if clip.get("name") != info["name"]]
        self.clips.append(info)
        log(f"clean start {clean.name}: {info['duration']:.2f}s from {raw.name} at {seconds:.2f}s")
        return info

    def clip_c02_start(self) -> str:
        run_id = self._start_run("protected", "c02_start_v3")
        self.runs["c02"] = {"run_id": run_id, "mode": "protected"}
        record = self._require_ui().wait_terminal_run(run_id)
        self.runs["c02"].update(
            state=record.get("state"),
            verdict=record.get("verdict"),
            events=(record.get("events") or {}).get("count"),
            finished_at=record.get("finished_at"),
        )
        log(f"c02 terminal: {record.get('state')} verdict={record.get('verdict')} events={(record.get('events') or {}).get('count')}")
        return run_id

    def clip_c02_report(self, run_id: str) -> None:
        ui = self._require_ui()
        ui.wait_report(run_id)
        ui.goto(f"#/reports/{run_id}")
        ui.wait_text("Host verdict", 30)
        ui.wait_text("Metrics", 20)
        ui.js("window.scrollTo(0, 0)")
        time.sleep(0.6)

        def action() -> None:
            time.sleep(2.5)
            ui.scroll_to_heading("Metrics", 1800)
            time.sleep(2.8)
            moved = ui.scroll_to_heading("Assertions", 1600)
            if not moved:
                ui.scroll_to_y(ui.js("document.body.scrollHeight") * 0.6, 1600)
            time.sleep(1.0)

        info = self._record("c02_report_v3", action, hold=4.0)
        info["run_id"] = run_id

    def clip_c02_timeline(self, run_id: str) -> None:
        ui = self._require_ui()
        ui.goto(f"#/runs/{run_id}")
        ui.wait_text("Target timeline", 30)
        ui.wait_js("document.querySelectorAll('.timeline .tl-lane').length > 0", 30)
        time.sleep(1.0)
        ui.scroll_to_timeline()
        time.sleep(0.7)
        self._measure("c02_timeline_v3", require=True, phase="before")

        def action() -> None:
            # The whole timeline fits in the 1080p viewport; do not scroll it
            # out of frame.  Hold long enough to read the fault markers.
            time.sleep(7.0)

        info = self._record("c02_timeline_v3", action, hold=2.0)
        info["run_id"] = run_id
        self._measure("c02_timeline_v3", require=True, phase="after")

    def clip_c02_diagnosis(self, run_id: str) -> None:
        ui = self._require_ui()
        ui.goto(f"#/runs/{run_id}")
        ui.wait_text("Fault dependency graph", 40)
        ui.wait_text("Diagnosis", 40)
        time.sleep(1.5)
        self._measure("c02_diagnosis_v3", require=True, phase="before")
        ui.scroll_to_heading("Fault dependency graph", 1200)
        time.sleep(0.6)
        self._measure("c02_diagnosis_v3", require=True, phase="scrolled")

        def action() -> None:
            time.sleep(2.4)
            moved = ui.scroll_to_heading("Diagnosis", 1600)
            if not moved:
                ui.scroll_to_y(ui.js("window.scrollY") + 500, 1600)
            time.sleep(1.5)

        info = self._record("c02_diagnosis_v3", action, hold=5.0)
        info["run_id"] = run_id
        self._measure("c02_diagnosis_v3", require=True, phase="after")

    def clip_c01_start(self) -> str:
        run_id = self._start_run("unprotected", "c01_start_v3")
        self.runs["c01"] = {"run_id": run_id, "mode": "unprotected"}
        record = self._require_ui().wait_terminal_run(run_id)
        self.runs["c01"].update(
            state=record.get("state"),
            verdict=record.get("verdict"),
            events=(record.get("events") or {}).get("count"),
            finished_at=record.get("finished_at"),
        )
        log(f"c01 terminal: {record.get('state')} verdict={record.get('verdict')} events={(record.get('events') or {}).get('count')}")
        return run_id

    def clip_c01_report(self, run_id: str) -> None:
        ui = self._require_ui()
        ui.wait_report(run_id)
        ui.goto(f"#/reports/{run_id}")
        ui.wait_text("Host verdict", 30)
        ui.wait_text("Metrics", 20)
        ui.js("window.scrollTo(0, 0)")
        time.sleep(0.6)

        def action() -> None:
            time.sleep(2.5)
            ui.scroll_to_heading("Metrics", 1700)
            time.sleep(2.6)
            moved = ui.scroll_to_heading("Assertions", 1500)
            if not moved:
                ui.scroll_to_y(ui.js("document.body.scrollHeight") * 0.6, 1500)
            time.sleep(1.0)

        info = self._record("c01_report_v3", action, hold=4.5)
        info["run_id"] = run_id

    def clip_live_start(self, scenario: str, name: str) -> str:
        """Start one allowlisted P1 scenario from the real Scenarios view."""
        run_id = self._start_run("protected", name, scenario=scenario)
        record = self._require_ui().wait_terminal_run(run_id, timeout=180.0)
        report_ready = False
        try:
            self._require_ui().wait_report(run_id, timeout=120.0)
            report_ready = True
        except TimeoutError:
            pass
        metrics: dict[str, Any] = {}
        assertions: list[dict[str, Any]] = []
        if report_ready:
            try:
                report = api_get(f"/api/v1/runs/{run_id}/report?format=json")
                metrics = dict(report.get("metrics") or {})
                assertions = list(report.get("assertions") or [])
            except Exception:
                report_ready = False
        self.runs[scenario] = {
            "run_id": run_id,
            "mode": "protected",
            "state": record.get("state"),
            "verdict": record.get("verdict"),
            "events": (record.get("events") or {}).get("count"),
            "finished_at": record.get("finished_at"),
            "report_ready": report_ready,
            "metrics": metrics,
            "assertions": assertions,
        }
        log(
            f"{scenario} terminal: {record.get('state')} verdict={record.get('verdict')} "
            f"events={(record.get('events') or {}).get('count')} metrics={len(metrics)}"
        )
        return run_id

    def clip_p1_report(self, run_id: str, name: str, key: str, hold: float = 4.5) -> None:
        ui = self._require_ui()
        ui.wait_report(run_id, timeout=120.0)
        ui.goto(f"#/reports/{run_id}")
        ui.wait_text("Host verdict", 30)
        ui.wait_text("Metrics", 30)
        ui.js("window.scrollTo(0, 0)")
        time.sleep(0.6)
        report = api_get(f"/api/v1/runs/{run_id}/report?format=json")
        target = self.runs.setdefault(key, {})
        target["metrics"] = dict(report.get("metrics") or {})
        target["assertions"] = list(report.get("assertions") or [])

        def action() -> None:
            time.sleep(2.2)
            ui.scroll_to_heading("Metrics", 1600)
            time.sleep(3.4)
            moved = ui.scroll_to_heading("Assertions", 1500)
            if not moved:
                ui.scroll_to_y(ui.js("document.body.scrollHeight") * 0.58, 1500)
            time.sleep(1.2)

        info = self._record(name, action, hold=hold)
        info["run_id"] = run_id

    def clip_capabilities(self) -> None:
        ui = self._require_ui()
        ui.goto("#/capabilities")
        ui.wait_text("Feature status", 30)
        ui.wait_text("Kernel Trace Viewer", 30)
        ui.js("window.scrollTo(0, 0)")
        time.sleep(0.5)

        def action() -> None:
            time.sleep(2.4)
            ui.scroll_to_heading("Feature status", 1200)
            time.sleep(2.6)
            ui.scroll_to_heading("Kernel Trace Viewer", 1600)
            time.sleep(1.0)
            ui.scroll_to_heading("Recovery backend selection", 1600)
            time.sleep(1.0)

        self._record("capabilities_v3", action, hold=4.5)

    def clip_benchmarks(self) -> None:
        ui = self._require_ui()
        ui.goto("#/benchmarks")
        ui.wait_text("Benchmark comparison", 30)
        ui.wait_text("Configuration medians", 30)
        ui.js("window.scrollTo(0, 0)")
        time.sleep(0.5)

        def action() -> None:
            time.sleep(2.4)
            ui.scroll_to_heading("Receipt identity", 1200)
            time.sleep(2.2)
            ui.scroll_to_heading("Configuration medians", 1600)
            time.sleep(2.2)
            moved = ui.scroll_to_heading("Bootstrap comparison", 1500)
            if not moved:
                ui.scroll_to_y(ui.js("window.scrollY") + 420, 1500)
            time.sleep(1.0)

        self._record("benchmarks_v3", action, hold=4.5)

    def reports(self) -> None:
        """Re-record only the four report clips for the runs in session.json."""
        self.setup()
        runs = self.report.get("runs") or {}
        c02 = (runs.get("c02") or {}).get("run_id")
        c01 = (runs.get("c01") or {}).get("run_id")
        cpu = (runs.get("cpu-load") or {}).get("run_id")
        sensor = (runs.get("sensor-fault") or {}).get("run_id")
        if not all((c02, c01, cpu, sensor)):
            raise RuntimeError("session.json does not hold all four run ids")
        self.clip_c02_report(str(c02))
        self.clip_c01_report(str(c01))
        self.clip_p1_report(str(cpu), "cpu_load_report_v3", "cpu-load", hold=4.5)
        self.clip_p1_report(str(sensor), "sensor_fault_report_v3", "sensor-fault", hold=4.5)
        self.save()

    # -- terminal ----------------------------------------------------------
    def terminal(self) -> dict[str, Any]:
        go = WORK / "terminal.go"
        done = WORK / "terminal.done"
        script = WORK / "terminal_capture_v3.ps1"
        WORK.mkdir(parents=True, exist_ok=True)
        for path in (go, done):
            path.unlink(missing_ok=True)
        ps1 = r"""
$ErrorActionPreference = 'Stop'
Set-Location (Resolve-Path (Join-Path $PSScriptRoot '..\..\..')).Path
$host.UI.RawUI.WindowTitle = 'RL Capture Terminal'
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class ConFont {
  [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
  public struct CONSOLE_FONT_INFO_EX {
    public uint cbSize; public uint nFont; public short dwFontSizeX; public short dwFontSizeY;
    public int FontFamily; public int FontWeight;
    [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 32)] public string FaceName;
  }
  [DllImport("kernel32.dll", SetLastError=true)] public static extern IntPtr GetStdHandle(int n);
  [DllImport("kernel32.dll", SetLastError=true)] public static extern bool SetCurrentConsoleFontEx(IntPtr h, bool max, ref CONSOLE_FONT_INFO_EX f);
  public static void Set(int size) {
    IntPtr h = GetStdHandle(-11);
    var f = new CONSOLE_FONT_INFO_EX();
    f.cbSize = (uint)Marshal.SizeOf(f); f.FaceName = "Consolas"; f.FontFamily = 54;
    f.dwFontSizeX = 0; f.dwFontSizeY = (short)size; f.FontWeight = 400;
    SetCurrentConsoleFontEx(h, false, ref f);
  }
}
'@
[ConFont]::Set(28)
try {
  $b = $Host.UI.RawUI.BufferSize; $b.Width = 130; $b.Height = 60; $Host.UI.RawUI.BufferSize = $b
} catch { }
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class ConWin {
  [DllImport("kernel32.dll")] public static extern IntPtr GetConsoleWindow();
  [DllImport("user32.dll")] public static extern int GetWindowLong(IntPtr h, int i);
  [DllImport("user32.dll")] public static extern int SetWindowLong(IntPtr h, int i, int v);
  [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr h, IntPtr after, int x, int y, int cx, int cy, uint flags);
}
'@
$h = [ConWin]::GetConsoleWindow()
[void][ConWin]::SetWindowLong($h, -16, 0x96000000)
[void][ConWin]::SetWindowPos($h, [IntPtr]::Zero, 0, 0, 1920, 1080, 0x0060)
[Console]::CursorVisible = $false
Clear-Host
Write-Host 'PS> .\scripts\rl.ps1 target-smoke' -ForegroundColor Cyan
Write-Host ''
while (-not (Test-Path 'artifacts\media\work\terminal.go')) { Start-Sleep -Milliseconds 200 }
& .\scripts\rl.ps1 target-smoke
Write-Host ''
Write-Host 'target-smoke finished; real guest probe output above.' -ForegroundColor Green
Set-Content -Path 'artifacts\media\work\terminal.done' -Value 'done'
Start-Sleep -Seconds 7
"""
        script.write_text(ps1, encoding="utf-8-sig")
        process = subprocess.Popen(
            ["conhost.exe", "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
            cwd=ROOT,
            creationflags=subprocess.CREATE_NEW_CONSOLE,
        )
        try:
            hwnd = wait_until(lambda: _find_window_by_title("RL Capture Terminal"), 40, "terminal window")
            if not _foreground(hwnd):
                raise RuntimeError("could not bring the terminal window to the foreground")
            time.sleep(1.5)
            path = OUT / "terminal_target_smoke_v3.mp4"
            self.recorder.start(path)
            time.sleep(1.2)
            go.write_text("go", encoding="ascii")
            wait_until(done.exists, 90, "terminal target-smoke")
            time.sleep(5.0)
            info = self.recorder.stop()
            info["name"] = path.stem
            self.clips.append(info)
            self.report["terminal"] = info
            return info
        finally:
            go.unlink(missing_ok=True)
            done.unlink(missing_ok=True)
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.terminate()

    # -- QEMU TCG terminal -------------------------------------------------
    def qemu_terminal(self) -> None:
        """Film the real QEMU bring-up, C02 attempts, receipt and stop."""
        stage = WORK / "qemu"
        stage.mkdir(parents=True, exist_ok=True)
        for item in stage.glob("*"):
            item.unlink()
        script = WORK / "qemu_capture_v3.ps1"
        ps1 = r"""
$ErrorActionPreference = 'Continue'
Set-Location (Resolve-Path (Join-Path $PSScriptRoot '..\..\..')).Path
$host.UI.RawUI.WindowTitle = 'RL QEMU TCG'
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class ConFontQ {
  [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
  public struct CONSOLE_FONT_INFO_EX {
    public uint cbSize; public uint nFont; public short dwFontSizeX; public short dwFontSizeY;
    public int FontFamily; public int FontWeight;
    [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 32)] public string FaceName;
  }
  [DllImport("kernel32.dll", SetLastError=true)] public static extern IntPtr GetStdHandle(int n);
  [DllImport("kernel32.dll", SetLastError=true)] public static extern bool SetCurrentConsoleFontEx(IntPtr h, bool max, ref CONSOLE_FONT_INFO_EX f);
  public static void Set(int size) {
    IntPtr h = GetStdHandle(-11);
    var f = new CONSOLE_FONT_INFO_EX();
    f.cbSize = (uint)Marshal.SizeOf(f); f.FaceName = "Consolas"; f.FontFamily = 54;
    f.dwFontSizeX = 0; f.dwFontSizeY = (short)size; f.FontWeight = 400;
    SetCurrentConsoleFontEx(h, false, ref f);
  }
}
'@
[ConFontQ]::Set(23)
try {
  $b = $Host.UI.RawUI.BufferSize; $b.Width = 160; $b.Height = 70; $Host.UI.RawUI.BufferSize = $b
} catch { }
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class ConWinQ {
  [DllImport("kernel32.dll")] public static extern IntPtr GetConsoleWindow();
  [DllImport("user32.dll")] public static extern int GetWindowLong(IntPtr h, int i);
  [DllImport("user32.dll")] public static extern int SetWindowLong(IntPtr h, int i, int v);
  [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr h, IntPtr after, int x, int y, int cx, int cy, uint flags);
}
'@
$h = [ConWinQ]::GetConsoleWindow()
[void][ConWinQ]::SetWindowLong($h, -16, 0x96000000)
[void][ConWinQ]::SetWindowPos($h, [IntPtr]::Zero, 0, 0, 1920, 1080, 0x0060)
[Console]::CursorVisible = $false
Clear-Host
Write-Host 'ResilienceLab · QEMU TCG target · software emulation' -ForegroundColor Cyan
Write-Host '3 vCPU · 1 GiB · real QNX 8.0 image' -ForegroundColor DarkGray
Write-Host ''
function Wait-Stage($name) {
  while (-not (Test-Path ("artifacts\media\work\qemu\" + $name + ".go"))) { Start-Sleep -Milliseconds 200 }
}
function Finish-Stage($name) {
  Set-Content -Path ("artifacts\media\work\qemu\" + $name + ".done") -Value 'done'
}
Wait-Stage 'bringup'
Write-Host ''
Write-Host 'PS> .\scripts\rl.ps1 qemu-bringup' -ForegroundColor Cyan
& .\scripts\rl.ps1 qemu-bringup
Finish-Stage 'bringup'
Wait-Stage 'c02'
Write-Host ''
$passed = $false
$attempt = 0
while (-not $passed -and $attempt -lt 3) {
  $attempt++
  Write-Host ("PS> .\scripts\rl.ps1 qemu-c02   # attempt {0} of up to 3" -f $attempt) -ForegroundColor Cyan
  & .\scripts\rl.ps1 qemu-c02
  if ($LASTEXITCODE -eq 0) {
    $passed = $true
  } else {
    Write-Host ("attempt {0}: exit {1}; no PASS, retrying under TCG timing" -f $attempt, $LASTEXITCODE) -ForegroundColor Yellow
  }
}
Set-Content -Path 'artifacts\media\work\qemu\attempts.txt' -Value $attempt
Finish-Stage 'c02'
Wait-Stage 'receipt'
Write-Host ''
Write-Host 'PS> receipt: artifacts\qemu\qemu-c02.json' -ForegroundColor Cyan
$r = Get-Content 'artifacts\qemu\qemu-c02.json' -Raw | ConvertFrom-Json
Write-Host ''
Write-Host 'QEMU TCG · C02 receipt' -ForegroundColor Cyan
Write-Host ("build       {0}" -f $r.build_id)
Write-Host ("run_id      {0}" -f $r.run_id)
Write-Host ("result      {0}" -f $r.result)
Write-Host ("verdict     {0}" -f $r.verification.verdict)
Write-Host ("recovery_ms {0}" -f $r.verification.metrics.'recovery.duration_ms')
Write-Host ("events      {0}" -f $r.events.count)
Write-Host ("events_sha  {0}" -f $r.events.sha256)
Write-Host ("attempts    {0}" -f $attempt)
Finish-Stage 'receipt'
Wait-Stage 'stop'
Write-Host ''
Write-Host 'PS> .\scripts\rl.ps1 qemu-stop' -ForegroundColor Cyan
& .\scripts\rl.ps1 qemu-stop
Finish-Stage 'stop'
Write-Host ''
Write-Host 'QEMU TCG target stopped.' -ForegroundColor Green
Start-Sleep -Seconds 8
"""
        script.write_text(ps1, encoding="utf-8-sig")
        process = subprocess.Popen(
            ["conhost.exe", "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-File", str(script)],
            cwd=ROOT,
            creationflags=subprocess.CREATE_NEW_CONSOLE,
        )
        clips: list[dict[str, Any]] = []
        try:
            hwnd = wait_until(lambda: _find_window_by_title("RL QEMU TCG"), 40, "QEMU terminal window")
            if not _foreground(hwnd):
                raise RuntimeError("could not bring the QEMU terminal window to the foreground")
            time.sleep(1.6)
            stages = (
                ("bringup", 3.0, 320),
                ("c02", 4.0, 360),
                ("receipt", 5.0, 90),
                ("stop", 2.5, 60),
            )
            for name, hold, timeout in stages:
                path = OUT / f"qemu_{name}_v3.mp4"
                self.recorder.start(path)
                time.sleep(1.0)
                (stage / f"{name}.go").write_text("go", encoding="ascii")
                wait_until((stage / f"{name}.done").exists, timeout, f"QEMU {name}")
                time.sleep(hold)
                info = self.recorder.stop()
                info["name"] = path.stem
                info["stage"] = name
                self.clips = [clip for clip in self.clips if clip.get("name") != info["name"]]
                self.clips.append(info)
                clips.append(info)
                log(f"qemu stage {name}: {info['duration']:.2f}s")
            attempts_file = stage / "attempts.txt"
            self.report["qemu"] = {
                "stages": clips,
                "attempts": int(attempts_file.read_text().strip()) if attempts_file.is_file() else None,
            }
            self.measurements.append({"qemu": "no timeline in this terminal scene"})
        finally:
            # Always stop the module-owned QEMU target, even if capture failed.
            subprocess.run(
                [str(ROOT / ".venv" / "Scripts" / "python.exe"), str(ROOT / "scripts" / "rl.py"),
                 "qemu-stop"],
                cwd=ROOT, capture_output=True, text=True, timeout=90,
            )
            try:
                process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                process.terminate()

    # -- orchestration -----------------------------------------------------
    def run_all(self) -> None:
        self.setup()
        c02 = self.clip_c02_start()
        self.trim_start("c02_start_v3")
        self.clip_c02_report(c02)
        self.clip_c02_timeline(c02)
        self.clip_c02_diagnosis(c02)
        c01 = self.clip_c01_start()
        self.trim_start("c01_start_v3")
        self.clip_c01_report(c01)
        for scenario, name in (("cpu-load", "cpu_load_start_v3"),
                               ("sensor-fault", "sensor_fault_start_v3")):
            run_id = self.clip_live_start(scenario, name)
            self.trim_start(name, seconds=4.55)
            self.clip_p1_report(run_id, f"{scenario.replace('-', '_')}_report_v3", scenario, hold=4.5)
        self.clip_capabilities()
        self.clip_benchmarks()
        self.qemu_terminal()
        self.save()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("setup", "all", "reports", "terminal", "qemu", "trim", "table", "stop"), nargs="?", default="all")
    parser.add_argument("--keep-chrome", action="store_true", help="leave the capture Chrome running")
    args = parser.parse_args()
    if args.action == "table":
        path = OUT / "session.json"
        if not path.exists():
            print("no session.json")
            return 2
        data = json.loads(path.read_text(encoding="utf-8"))
        for clip in data.get("clips", []):
            print(f"{clip['name']}\t{clip['duration']:.3f}\t{clip['width']}x{clip['height']}\t{clip['fps']}\t{clip['path']}")
        return 0
    if args.action == "stop":
        # Kill only the Chrome that owns our CDP port, never the user's browser.
        out = subprocess.check_output(["netstat", "-ano"], text=True, errors="replace")
        pids = {
            line.split()[-1]
            for line in out.splitlines()
            if ":9222" in line and "LISTENING" in line
        }
        for pid in pids:
            subprocess.run(["taskkill", "/PID", pid, "/T", "/F"], capture_output=True)
        print(f"stopped capture Chrome pids: {', '.join(sorted(pids)) or 'none'}")
        return 0
    capture = Capture(keep_chrome=args.keep_chrome)
    try:
        if args.action == "setup":
            capture.setup()
            print(json.dumps({"window": capture.window, "viewport": capture.report.get("viewport")}, indent=2))
        elif args.action == "terminal":
            capture.terminal()
            capture.save()
        elif args.action == "reports":
            capture.reports()
        elif args.action == "qemu":
            capture.qemu_terminal()
            capture.save()
        elif args.action == "trim":
            capture.trim_start("c02_start_v3")
            capture.trim_start("c01_start_v3")
            capture.save()
        else:
            capture.run_all()
        return 0
    except Exception as error:
        print(f"ERROR: {type(error).__name__}: {error}", file=sys.stderr)
        capture.save()
        return 2
    finally:
        capture.close()


if __name__ == "__main__":
    raise SystemExit(main())
