"""Produce the local ResilienceLab demo video from real recorded evidence.

This script is additive: it does not touch the QNX runner or the host API. It
builds the narration with Kokoro (a local neural voice run from a separate
virtual environment, no network), renders the
title/architecture/matrix cards with the installed Chrome (no network), and
composes the already-recorded live clips into one 1920x1080 H.264/AAC file with
a burned caption track and an SRT sidecar.

Stages
------
    python scripts/rl_demo.py voice
    python scripts/rl_demo.py cards
    python scripts/rl_demo.py terminal
    python scripts/rl_demo.py compose
    python scripts/rl_demo.py verify

All outputs live under ``artifacts/media`` (git-ignored).  The live dashboard
clips are recorded separately from the real Host API; see
``docs/DEMO_PRODUCTION.md`` for the exact recording procedure and the run IDs.

The speech is local (Kokoro ONNX, no network), the cards are local HTML rendered by the
installed Chrome, and the matrix numbers are read from the final matrix JSON.
Nothing is uploaded and no third-party voice, music or footage is used.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import time
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
MEDIA = ROOT / "artifacts" / "media"
WORK = MEDIA / "work"
CARDS = MEDIA / "cards"
VOICE = MEDIA / "vo"
CAPTURES = MEDIA / "captures"
OUT = MEDIA / "out"
MATRIX = ROOT / "artifacts" / "matrix" / "20261206T153820Z-20b12e7f" / "matrix.json"
FINAL_MP4 = OUT / "resiliencelab-demo.mp4"
FINAL_SRT = OUT / "resiliencelab-demo.srt"
ASS_FILE = OUT / "resiliencelab-demo.ass"
CAPTURES = MEDIA / "captures_v3"
# The final build was made from the committed tree, so the manifest's
# source_revision is the tested tree; no parent revision needs explaining.
TESTED_REVISION = "f41d9cf10e0e927ef2d651b019a359dc9fdf6a7b"
MANIFEST_SOURCE = "f41d9cf10e0e927ef2d651b019a359dc9fdf6a7b"
BUILD_ID = "20261206T153409Z-9498a1a7"
MATRIX_ID = "20261206T153820Z-20b12e7f"

TTS_HOME = Path(os.environ.get("LOCALAPPDATA", "")) / "ResilienceLab" / "tts"
TTS_PYTHON = TTS_HOME / "venv" / "Scripts" / "python.exe"
TTS_MODEL = TTS_HOME / "kokoro-v1.0.onnx"
TTS_VOICES = TTS_HOME / "voices-v1.0.bin"
SPEECH_ENGINE = "Kokoro-82M v1.0 (kokoro-onnx, local ONNX, synthetic voice)"
# af_sky is the softest/warmest of the five installed Kokoro English voices by
# measured median F0 and spectral centroid (see docs/DEMO_PRODUCTION.md).  The
# slower rate and the short inter-sentence pauses replace the earlier brisk
# af_heart at 1.04.
SPEECH_VOICE = "af_sky"
SPEECH_RATE = 0.94
LEAD_S = 0.32
TAIL_S = 0.40
GAP_S = 0.24

W, H, FPS = 1920, 1080, 30
BG = "0x0b0e14"


@dataclass
class Scene:
    """One narrated scene and its on-screen mode label."""

    sid: str
    title: str
    label: str | None
    label_style: str
    units: list[str] = field(default_factory=list)


SCENES: list[Scene] = [
    Scene("01_problem", "Problem", "STORED · CARD", "LabelStored", [
        "A control loop is only as good as its weakest input.",
        "When a service dies, a naive loop stalls, or publishes stale data.",
        "ResilienceLab measures that on QNX, then shows a protected recovery.",
    ]),
    Scene("02_architecture", "Architecture and QNX technologies", "STORED · CARD", "LabelStored", [
        "Four small QNX programs: sensor, fusion, control, and a supervisor.",
        "Every call arms a send and reply timeout before it sends.",
        "The host only orchestrates. It is never in the control loop.",
    ]),
    Scene("03_c02", "Live protected crash (C02)", "LIVE · QNX", "LabelLive", [
        "This is a live protected crash, started from the dashboard.",
        "At four seconds, fusion is killed with signal nine.",
        "The supervisor starts generation two, and control falls back to zero speed.",
        "Recovery: about one hundred ninety milliseconds. Verdict: pass.",
    ]),
    Scene("04_c01", "Unprotected contrast (C01)", "LIVE · QNX", "LabelLive", [
        "Same crash, unprotected.",
        "Nobody restarts fusion, so control waits on the dead endpoint.",
        "Valid output falls to about twenty percent. This is an advisory comparison.",
    ]),
    Scene("05_timeline", "Recovery and diagnostic timeline", "LIVE · QNX", "LabelLive", [
        "The timeline uses real events: fault, exit, generation two, fallback, and stable recovery.",
        "The host re-derives the verdict from the raw event log.",
    ]),
    Scene("06_cpu", "Live CPU-load preset", "LIVE · QNX", "LabelLive", [
        "Now two bounded fault presets, live on the same guest.",
        "CPU load: zero deadline misses, and p95 latency under two milliseconds.",
    ]),
    Scene("07_sensor", "Live sensor-fault preset", "LIVE · QNX", "LabelLive", [
        "The sensor fault degrades output to about sixteen percent, then recovers in about thirty milliseconds.",
        "Both presets pass, started from the dashboard, on this build.",
    ]),
    Scene("08_qemu", "QEMU TCG target", "QEMU · TCG", "LabelQemu", [
        "This is the QEMU target: software emulation, one gigabyte, three virtual CPUs.",
        "Ten of ten protected crash runs passed on the fixed build.",
        "An earlier heartbeat teardown race was root-caused and fixed in the target, not hidden by a threshold.",
        "The receipt is retained locally, with the event hash.",
        "QEMU timing is not hardware or VMware timing.",
    ]),
    Scene("09_matrix", "Protected versus unprotected results", "STORED · MATRIX", "LabelStored", [
        "The final matrix: three rounds, twenty four passes, twenty two live QNX runs.",
        "Protected recovery: median one hundred ninety milliseconds.",
        "Unprotected valid output: zero point two zero one, advisory. Delay misses one in ten deadlines.",
    ]),
    Scene("10_capabilities", "Capability status", "HOST-ONLY", "LabelHost", [
        "Kernel tracing and HAM are unsupported. The resource manager is disabled.",
        "The dashboard says so.",
    ]),
    Scene("11_benchmarks", "Observability overhead", "HOST-ONLY", "LabelHost", [
        "Forty runs, five configurations. Every interval includes zero.",
        "No overhead is claimed.",
    ]),
    Scene("12_diagnosis", "Dependency graph and rule-based diagnosis", "LIVE · ANALYSIS", "LabelLive", [
        "The dependency graph and diagnosis come from real events.",
        "The rules cite their evidence. No model, no network.",
    ]),
    Scene("13_conclusion", "Reproducibility and limits", "STORED · CARD", "LabelStored", [
        "Frozen configs, hash pinned builds, and one matrix command make this reproducible.",
        "This is a VMware guest, not a hardware real time guarantee.",
        "The source is public on GitHub under Apache two point zero, and the commands and evidence are reproducible.",
    ]),
]


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #

def _run(args: list[str], *, cwd: Path | None = None, timeout: int = 600,
         check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        args, cwd=cwd or ROOT, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout,
    )
    if check and result.returncode != 0:
        raise SystemExit(
            f"command failed ({result.returncode}): {' '.join(args)}\n"
            f"{result.stdout[-2000:]}\n{result.stderr[-2000:]}"
        )
    return result


def _ffprobe_duration(path: Path) -> float:
    result = _run([
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=nw=1:nk=1", str(path),
    ])
    return float(result.stdout.strip())


def _ffprobe_stream(path: Path) -> dict[str, Any]:
    result = _run([
        "ffprobe", "-v", "error", "-show_entries",
        "format=duration:stream=codec_type,codec_name,width,height,r_frame_rate,sample_rate,channels,duration",
        "-of", "json", str(path),
    ])
    return json.loads(result.stdout)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _chrome() -> Path:
    candidates = [
        Path(os.environ.get("CHROME", "")),
        Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
        Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
    ]
    for item in candidates:
        if item and item.is_file():
            return item
    raise SystemExit("Chrome not found; set CHROME to chrome.exe")


def _srt_time(seconds: float) -> str:
    ms = max(0, int(round(seconds * 1000)))
    hours, rem = divmod(ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def _ass_time(seconds: float) -> str:
    cs = max(0, int(round(seconds * 100)))
    hours, rem = divmod(cs, 360_000)
    minutes, rem = divmod(rem, 6_000)
    secs, centis = divmod(rem, 100)
    return f"{hours:d}:{minutes:02d}:{secs:02d}.{centis:02d}"


def _wrap(text: str, width: int = 62) -> list[str]:
    words = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if len(candidate) <= width or not current:
            current = candidate
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


# --------------------------------------------------------------------------- #
# narration (local Kokoro neural voice)
# --------------------------------------------------------------------------- #

def _voice_units() -> list[dict[str, Any]]:
    units: list[dict[str, Any]] = []
    for scene in SCENES:
        for index, text in enumerate(scene.units, start=1):
            units.append({
                "id": f"{scene.sid}_{index:02d}",
                "scene": scene.sid,
                "text": text,
                "wav": str((VOICE / scene.sid / f"{index:02d}.wav").relative_to(ROOT)),
            })
    return units


def _synthesize(units: list[dict[str, Any]], manifest: Path) -> None:
    """Run Kokoro in its own venv, then resample each unit to 48 kHz mono PCM."""
    for needed in (TTS_PYTHON, TTS_MODEL, TTS_VOICES):
        if not needed.is_file():
            raise SystemExit(f"missing TTS component: {needed.name} (see docs/DEMO_PRODUCTION.md)")
    manifest.write_text(json.dumps({
        "voice": SPEECH_VOICE, "speed": SPEECH_RATE,
        "model": str(TTS_MODEL), "voices": str(TTS_VOICES),
        "units": [{"id": u["id"], "text": u["text"], "wav": str(ROOT / u["wav"])} for u in units],
    }), encoding="utf-8")
    result = _run([str(TTS_PYTHON), str(ROOT / "scripts" / "rl_demo_tts.py"), str(manifest)],
                  timeout=1800)
    print(result.stdout.strip().splitlines()[-1])
    for unit in units:
        raw = ROOT / unit["wav"]
        tmp = raw.with_suffix(".48k.wav")
        _run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(raw),
              "-ar", "48000", "-ac", "1", "-c:a", "pcm_s16le", str(tmp)], timeout=120)
        tmp.replace(raw)


def _concat_wavs(parts: list[Path], out: Path, gaps: list[float]) -> float:
    """Concatenate 48 kHz mono PCM wavs with silence gaps; return seconds."""
    with wave.open(str(parts[0]), "rb") as first:
        params = first.getparams()
        if params.nchannels != 1 or params.sampwidth != 2 or params.framerate != 48000:
            raise SystemExit(f"unexpected wav format: {params}")
    with wave.open(str(out), "wb") as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(48000)
        for index, part in enumerate(parts):
            with wave.open(str(part), "rb") as source:
                target.writeframes(source.readframes(source.getnframes()))
            if index < len(gaps) and gaps[index] > 0:
                frames = int(round(gaps[index] * 48000))
                target.writeframes(b"\x00\x00" * frames)
    return _ffprobe_duration(out)


def voice() -> int:
    """Synthesize the narration, scene WAVs, SRT and timing manifest."""
    for directory in (WORK, VOICE, OUT):
        directory.mkdir(parents=True, exist_ok=True)
    units = _voice_units()
    if not units:
        raise SystemExit("no narration units")
    manifest = WORK / "voice-units.json"
    _synthesize(units, manifest)

    durations: dict[str, float] = {}
    for unit in units:
        path = ROOT / unit["wav"]
        if not path.is_file():
            raise SystemExit(f"missing synthesized wav: {path}")
        durations[unit["id"]] = _ffprobe_duration(path)

    scenes: list[dict[str, Any]] = []
    all_cues: list[dict[str, Any]] = []
    clock = 0.0
    for scene in SCENES:
        scene_units = [u for u in units if u["scene"] == scene.sid]
        parts: list[Path] = []
        gaps: list[float] = []
        # lead-in silence as a generated wav
        lead = WORK / f"{scene.sid}_lead.wav"
        with wave.open(str(lead), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(48000)
            handle.writeframes(b"\x00\x00" * int(round(LEAD_S * 48000)))
        parts.append(lead)
        gaps.append(0.0)
        for index, unit in enumerate(scene_units):
            parts.append(ROOT / unit["wav"])
            gaps.append(GAP_S)
            cue_start = clock + LEAD_S + sum(durations[u["id"]] + GAP_S for u in scene_units[:index])
            cue_end = cue_start + durations[unit["id"]]
            all_cues.append({
                "scene": scene.sid,
                "unit": unit["id"],
                "text": unit["text"],
                "start": cue_start,
                "end": cue_end,
            })
        scene_wav = VOICE / f"{scene.sid}.wav"
        body = _concat_wavs(parts, scene_wav, gaps)
        # append the scene tail by rewriting the PCM file
        with wave.open(str(scene_wav), "rb") as handle:
            params = handle.getparams()
            frames = handle.readframes(handle.getnframes())
        with wave.open(str(scene_wav), "wb") as handle:
            handle.setnchannels(params.nchannels)
            handle.setsampwidth(params.sampwidth)
            handle.setframerate(params.framerate)
            handle.writeframes(frames)
            handle.writeframes(b"\x00\x00" * int(round(TAIL_S * 48000)))
        body = _ffprobe_duration(scene_wav)
        scenes.append({
            "id": scene.sid,
            "title": scene.title,
            "label": scene.label,
            "label_style": scene.label_style,
            "start": clock,
            "duration": body,
            "wav": str(scene_wav.relative_to(ROOT)),
        })
        clock += body

    # global voice track
    final_voice = VOICE / "narration.wav"
    with wave.open(str(final_voice), "wb") as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(48000)
        for scene in scenes:
            with wave.open(str(ROOT / scene["wav"]), "rb") as source:
                target.writeframes(source.readframes(source.getnframes()))

    manifest_out = {
        "voice": SPEECH_VOICE,
        "engine": SPEECH_ENGINE,
        "speed": SPEECH_RATE,
        "total_seconds": clock,
        "scenes": scenes,
        "cues": all_cues,
    }
    (MEDIA / "voice.json").write_text(json.dumps(manifest_out, indent=2), encoding="utf-8")

    srt_lines: list[str] = []
    for index, cue in enumerate(all_cues, start=1):
        text = "\n".join(_wrap(f"[{cue['scene']}] " if False else cue["text"]))
        srt_lines.extend([
            str(index),
            f"{_srt_time(cue['start'])} --> {_srt_time(cue['end'])}",
            text,
            "",
        ])
    (OUT / "narration.base.srt").write_text("\n".join(srt_lines), encoding="utf-8")

    print(f"narration: {clock:.3f} s across {len(scenes)} scenes")
    for scene in scenes:
        print(f"  {scene['id']:<16} {scene['duration']:7.3f} s  {scene['label'] or ''}")
    return 0


# --------------------------------------------------------------------------- #
# cards and charts
# --------------------------------------------------------------------------- #

CARD_CSS = """
* { box-sizing: border-box; }
html, body { margin: 0; padding: 0; width: 1920px; height: 1080px;
  background: #0b0e14; color: #e6edf3;
  font-family: 'Segoe UI', Arial, sans-serif; overflow: hidden; }
.page { width: 1920px; height: 1080px; padding: 64px 84px; display: flex;
  flex-direction: column; }
.kicker { font-size: 22px; letter-spacing: 3px; color: #4dd4c6; font-weight: 600;
  text-transform: uppercase; }
h1 { font-size: 78px; line-height: 1.05; margin: 10px 0 0 0; font-weight: 700;
  letter-spacing: -1px; }
h2 { font-size: 46px; margin: 0 0 8px 0; font-weight: 650; letter-spacing: -0.5px; }
.sub { font-size: 26px; color: #8b949e; line-height: 1.35; margin-top: 12px; }
.rule { height: 1px; background: #21262d; margin: 28px 0; }
.grid { display: grid; gap: 22px; }
.card { background: #0f141c; border: 1px solid #21262d; border-radius: 14px;
  padding: 26px 28px; }
.card h3 { margin: 0 0 10px 0; font-size: 27px; font-weight: 650; color: #e6edf3; }
.card p { margin: 0; font-size: 21px; line-height: 1.4; color: #a9b4c0; }
.accent { color: #4dd4c6; }
.warn { color: #f0b429; }
.bad { color: #f85149; }
.mono { font-family: 'Cascadia Mono', Consolas, monospace; }
.footer { margin-top: auto; font-size: 19px; color: #6e7681; }
.pill { display: inline-block; padding: 6px 14px; border-radius: 999px;
  border: 1px solid currentColor; font-size: 18px; letter-spacing: 1px; font-weight: 600; }
"""


def _page(body: str) -> str:
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<style>{CARD_CSS}</style></head><body><div class='page'>{body}</div></body></html>"
    )


def _card_title() -> str:
    return _page(
        "<div class='kicker'>ResilienceLab</div>"
        "<div style='margin-top:120px'>"
        "<h1>Crash-first resilience<br>for a QNX control loop</h1>"
        "<div class='sub' style='font-size:30px;margin-top:24px'>"
        "A real VMware QNX 8.0 guest, a real process crash, and a protected recovery you can verify."
        "</div></div>"
        "<div style='display:flex;gap:14px;margin-top:36px'>"
        "<span class='pill accent'>LIVE SEGMENTS LABELLED</span>"
        "<span class='pill warn'>STORED EVIDENCE LABELLED</span>"
        "<span class='pill'>NO SYNTHETIC FOOTAGE</span>"
        "</div>"
    )


def _card_problem() -> str:
    return _page(
        "<div class='kicker'>Problem</div>"
        "<h1 style='font-size:64px;margin-top:16px'>The naive loop has two failure modes</h1>"
        "<div class='grid' style='grid-template-columns:1fr 1fr 1fr;margin-top:34px'>"
        "<div class='card'><h3 class='bad'>Crash</h3><p>The publisher dies. The consumer keeps "
        "the old endpoint and waits until its deadline.</p></div>"
        "<div class='card'><h3 class='warn'>Late reply</h3><p>A reply after the deadline is stale "
        "data. Publishing it is worse than saying degraded.</p></div>"
        "<div class='card'><h3>Undefined output</h3><p>Without a local fallback, the control "
        "output is UNAVAILABLE, not a defined zero-speed state.</p></div>"
        "</div>"
        "<div class='rule'></div>"
        "<div style='font-size:30px;line-height:1.45;max-width:1500px'>"
        "ResilienceLab measures the deadline cost on a real QNX guest, and proves a "
        "<span class='accent'>protected path</span> that keeps a valid, defined output through the crash."
        "</div>"
    )


def _card_architecture() -> str:
    return _page(
        "<div class='kicker'>Architecture</div>"
        "<h1 style='font-size:56px;margin-top:12px'>Four native QNX programs, one local recovery path</h1>"
        "<div style='display:grid;grid-template-columns:1.1fr 1fr;gap:26px;margin-top:28px'>"
        "<div class='card' style='border-color:#1f6f66'>"
        "<h3 class='accent'>QNX 8.0 guest · 2 vCPU / 2048 MiB</h3>"
        "<div class='mono' style='font-size:23px;line-height:1.75;color:#c9d1d9'>"
        "rl-supervisor &nbsp;spawn + waitpid + watchdog<br>"
        "rl-sensor &nbsp;&nbsp;&nbsp;&nbsp;10 ms publication<br>"
        "rl-fusion &nbsp;&nbsp;&nbsp;&nbsp;20 ms sample path<br>"
        "rl-control &nbsp;&nbsp;&nbsp;10 ms deadline<br>"
        "rl-gateway &nbsp;&nbsp;&nbsp;6 fixed operations, loopback"
        "</div>"
        "<p style='margin-top:18px'>MsgSend / MsgReply with a combined send+reply timeout armed "
        "immediately before each call.</p>"
        "</div>"
        "<div class='card'>"
        "<h3>Windows host</h3>"
        "<div class='mono' style='font-size:23px;line-height:1.75;color:#c9d1d9'>"
        "rl.ps1 / Host API + dashboard<br>"
        "pinned SSH / SFTP orchestration<br>"
        "evidence verifier: raw NDJSON to verdict"
        "</div>"
        "<p style='margin-top:18px'>The host is never in the control loop. Killing the API or the "
        "tunnel cannot stop local recovery.</p>"
        "</div></div>"
        "<div style='display:flex;gap:18px;margin-top:26px;font-size:20px;color:#8b949e'>"
        "<span class='pill accent'>TimerTimeout</span>"
        "<span class='pill accent'>name_attach / dispatch</span>"
        "<span class='pill accent'>posix_spawn + waitpid</span>"
        "<span class='pill accent'>bounded SPSC + NDJSON</span>"
        "<span class='pill accent'>generation handoff</span>"
        "</div>"
    )


def _matrix_values() -> dict[str, Any]:
    data = json.loads(MATRIX.read_text(encoding="utf-8"))
    if data["matrix_id"] != MATRIX_ID:
        raise SystemExit(f"unexpected matrix id: {data['matrix_id']}")
    if data["environment"]["build_id"] != BUILD_ID:
        raise SystemExit(f"unexpected build id: {data['environment']['build_id']}")
    aggregates = data["aggregates"]
    rows = data["rows"]
    live = sum(1 for row in rows if row.get("run_id") not in (None, "-"))
    passed = sum(1 for row in rows if row.get("verdict") == "PASS")
    return {
        "matrix_id": data["matrix_id"],
        "build_id": data["environment"]["build_id"],
        "source": TESTED_REVISION,
        "manifest_source": data["environment"].get("source_revision") or MANIFEST_SOURCE,
        "rounds": data["environment"]["rounds"],
        "valid": {k: aggregates[k]["control.valid_output_rate"]["median"] for k in ("B01", "B02", "C01", "C02", "D01", "D02")},
        "miss": {k: aggregates[k]["control.deadline_miss_rate"]["median"] for k in ("B01", "B02", "C01", "C02", "D01", "D02")},
        "c02": aggregates["C02"]["recovery.duration_ms"],
        "c01": aggregates["C01"]["control.valid_output_rate"],
        "d01": aggregates["D01"]["control.deadline_miss_rate"],
        "rows": len(rows),
        "live": live,
        "passed": passed,
    }


def _card_matrix() -> str:
    values = _matrix_values()
    order = ["B01", "B02", "C01", "C02", "D01", "D02"]
    protected = {"B01", "C02", "D02"}
    bars: list[str] = []
    for case in order:
        rate = float(values["valid"][case])
        height = max(4, int(round(rate * 300)))
        colour = "#4dd4c6" if case in protected else "#f0b429"
        bars.append(
            "<div style='display:flex;flex-direction:column;align-items:center;width:86px'>"
            f"<div style='font-size:19px;color:#c9d1d9;margin-bottom:8px'>{rate:.3f}</div>"
            f"<div style='width:62px;height:{height}px;background:{colour};border-radius:4px 4px 0 0'></div>"
            f"<div style='margin-top:8px;font-size:19px;color:#8b949e'>{case}</div>"
            "</div>"
        )
    c02 = values["c02"]
    return _page(
        "<div style='display:flex;justify-content:space-between;align-items:flex-start'>"
        "<div><div class='kicker'>Final matrix · protected vs unprotected</div>"
        "<h1 style='font-size:52px;margin-top:8px'>Protected runs keep valid output through the fault</h1></div>"
        "<div class='mono' style='font-size:17px;text-align:right;color:#8b949e'>"
        f"matrix {values['matrix_id']}<br>build {values['build_id']}<br>tested tree {values['source'][:12]}…<br>"
        f"{values['rounds']} rounds · {values['rows']} entries · {values['passed']} PASS</div></div>"
        "<div style='display:grid;grid-template-columns:1fr 520px;gap:34px;margin-top:20px'>"
        "<div class='card'>"
        "<h3>control.valid_output_rate · median of 3 rounds</h3>"
        "<div style='display:flex;align-items:flex-end;justify-content:space-around;height:380px;"
        "border-bottom:1px solid #30363d;padding:0 20px'>" + "".join(bars) + "</div>"
        "<div style='font-size:18px;color:#8b949e;margin-top:14px'>"
        "<span class='accent'>■</span> protected &nbsp;&nbsp; <span class='warn'>■</span> unprotected (advisory)"
        + "</div></div>"
        "<div style='display:flex;flex-direction:column;gap:16px'>"
        "<div class='card'><div style='font-size:18px;color:#8b949e'>C02 recovery · median [min, max]</div>"
        f"<div style='font-size:52px;font-weight:700;color:#4dd4c6'>{c02['median']} ms</div>"
        f"<div class='mono' style='font-size:20px;color:#a9b4c0'>[{c02['min']}, {c02['max']}] · target 500 ms</div></div>"
        "<div class='card'><div style='font-size:18px;color:#8b949e'>C01 valid output · median [min, max]</div>"
        f"<div style='font-size:52px;font-weight:700;color:#f0b429'>{values['c01']['median']}</div>"
        f"<div class='mono' style='font-size:20px;color:#a9b4c0'>[{values['c01']['min']}, {values['c01']['max']}] · advisory</div></div>"
        "<div class='card'><div style='font-size:18px;color:#8b949e'>D01 deadline miss rate · median</div>"
        f"<div style='font-size:44px;font-weight:700;color:#f85149'>{values['d01']['median']}</div>"
        "<div class='mono' style='font-size:18px;color:#a9b4c0'>30 ms delay &gt; 10 ms period</div></div>"
        f"<div class='card' style='border-color:#1f6f66'><div style='font-size:20px;color:#c9d1d9'>"
        f"{values['passed']}/{values['rows']} entries PASS · {values['live']} live QNX runs</div>"
        "<div style='font-size:17px;color:#8b949e;margin-top:6px'>E01 and E03 are host-side checks with no run of their own.</div></div>"
        "</div></div>"
    )


def _card_conclusion() -> str:
    return _page(
        "<div class='kicker'>Reproduce</div>"
        "<h1 style='font-size:56px;margin-top:10px'>Every number is one command away</h1>"
        "<div class='grid' style='grid-template-columns:1.15fr 1fr;margin-top:26px'>"
        "<div class='card'><h3>Windows quickstart</h3>"
        "<div class='mono' style='font-size:22px;line-height:1.85;color:#c9d1d9'>"
        ".\\scripts\\rl.ps1 doctor<br>"
        ".\\scripts\\rl.ps1 target-build<br>"
        ".\\scripts\\rl.ps1 target-deploy<br>"
        ".\\scripts\\rl.ps1 matrix --rounds 3<br>"
        ".\\scripts\\rl.ps1 release-check"
        "</div></div>"
        "<div class='card'><h3>What is pinned</h3>"
        "<p>Frozen v1 configs and schemas · 73-case shared contract fixture · hash-locked "
        "Python wheels · npm lockfile · manifest SHA-256 for every evidence file.</p>"
        "<p style='margin-top:12px'>Replay is labelled <span class='mono'>data_mode=replay</span> and "
        "never contacts QNX. Raw logs stay local until reviewed.</p></div></div>"
        "<div class='rule'></div>"
        "<div style='font-size:24px;line-height:1.5;color:#a9b4c0'>"
        "Limits: VMware guest, not physical hardware; percentiles are not averaged; "
        "unprotected rows are advisory. Source and evidence are public under Apache-2.0."
        "</div>"
    )


def _card_end() -> str:
    values = _matrix_values()
    return _page(
        "<div class='kicker'>ResilienceLab</div>"
        "<h1 style='font-size:72px;margin-top:24px'>A real crash.<br>A defined recovery.</h1>"
        "<div style='margin-top:36px;font-size:23px;line-height:1.85;color:#a9b4c0' class='mono'>"
        f"matrix&nbsp;&nbsp;&nbsp;{values['matrix_id']}<br>"
        f"build&nbsp;&nbsp;&nbsp;&nbsp;{values['build_id']}<br>"
        f"tree&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;{values['source']}"
        "</div>"
        "<div style='margin-top:30px;font-size:21px;line-height:1.7;color:#8b949e'>"
        "VMware QNX 8.0.0 x86_64 guest · 2 vCPU / 2048 MiB · SCHED_FIFO priority 10<br>"
        "QEMU TCG target · 3 vCPU / 1 GiB · 10 of 10 protected C02 runs PASS on this build<br>"
        "Earlier heartbeat teardown race was root-caused and fixed in the target<br>"
        "Source: github.com/FLmhp/resilience-lab · Apache-2.0 · commands and evidence reproducible<br>"
        "No REPLAY segment or label."
        "</div>"
    )


def cards() -> int:
    """Render title/problem/architecture/matrix/conclusion/end cards at 1080p."""
    CARDS.mkdir(parents=True, exist_ok=True)
    chrome = _chrome()
    pages = {
        "title.png": _card_title(),
        "problem.png": _card_problem(),
        "architecture.png": _card_architecture(),
        "matrix.png": _card_matrix(),
        "conclusion.png": _card_conclusion(),
        "end.png": _card_end(),
    }
    for name, html in pages.items():
        html_path = CARDS / name.replace(".png", ".html")
        png_path = CARDS / name
        html_path.write_text(html, encoding="utf-8")
        _run([
            str(chrome), "--headless=new", "--disable-gpu", "--hide-scrollbars",
            "--force-device-scale-factor=1", f"--window-size={W},{H}",
            f"--screenshot={png_path}",
            f"file:///{html_path.as_posix().lstrip('/')}",
        ], timeout=120)
        if not png_path.is_file():
            raise SystemExit(f"card render failed: {name}")
        print(f"card {name} {png_path.stat().st_size} bytes")
    return 0


# --------------------------------------------------------------------------- #
# terminal scene (classic console captured with gdigrab)
# --------------------------------------------------------------------------- #

TERM_TITLE = "RL Demo Terminal"


def _terminal_script(go_file: Path, done_file: Path) -> Path:
    script = WORK / "terminal-scene.ps1"
    script.write_text(
        f"$Host.UI.RawUI.WindowTitle = '{TERM_TITLE}'\n"
        "$Host.UI.RawUI.BufferSize = New-Object System.Management.Automation.Host.Size(150, 300)\n"
        "$Host.UI.RawUI.WindowSize = New-Object System.Management.Automation.Host.Size(150, 44)\n"
        "$Host.UI.RawUI.ForegroundColor = 'Gray'\n"
        "$Host.UI.RawUI.BackgroundColor = 'Black'\n"
        "Clear-Host\n"
        "function prompt { 'RL> ' }\n"
        "Set-Location -LiteralPath (Split-Path -Parent (Split-Path -Parent (Split-Path -Parent (Split-Path -Parent $PSCommandPath))))\n"
        "$Host.UI.RawUI.WindowTitle = '" + TERM_TITLE + "'\n"
        "Write-Host 'ResilienceLab demo terminal' -ForegroundColor Cyan\n"
        "Write-Host 'Real QNX guest over the pinned SSH transport.' -ForegroundColor DarkGray\n"
        "Write-Host ''\n"
        f"while (-not (Test-Path -LiteralPath '{go_file}')) {{ Start-Sleep -Milliseconds 100 }}\n"
        "Write-Host 'RL> .\\scripts\\rl.ps1 target-smoke' -ForegroundColor Gray\n"
        "& .\\scripts\\rl.ps1 target-smoke\n"
        "Write-Host ('RL> exit code ' + $LASTEXITCODE) -ForegroundColor Gray\n"
        "Write-Host ''\n"
        "Write-Host 'All probes are allowlisted; no guest file was removed.' -ForegroundColor DarkGray\n"
        "Start-Sleep -Seconds 6\n"
        f"Set-Content -LiteralPath '{done_file}' -Value 'done'\n"
        "exit 0\n",
        encoding="ascii",
    )
    return script


def _find_window(title: str) -> int:
    import ctypes

    user32 = ctypes.windll.user32
    handle = user32.FindWindowW(None, title)
    return int(handle or 0)


def terminal() -> int:
    """Record the real target-smoke command in a classic console window."""
    WORK.mkdir(parents=True, exist_ok=True)
    CAPTURES.mkdir(parents=True, exist_ok=True)
    go_file = WORK / "terminal-go"
    done_file = WORK / "terminal-done"
    for item in (go_file, done_file):
        item.unlink(missing_ok=True)
    script = _terminal_script(go_file, done_file)
    flags = 0x00000010  # CREATE_NEW_CONSOLE
    process = subprocess.Popen(
        ["C:\\Windows\\System32\\conhost.exe", "powershell.exe", "-NoProfile",
         "-ExecutionPolicy", "Bypass", "-File", str(script)],
        creationflags=flags,
    )
    deadline = time.time() + 30
    while time.time() < deadline:
        if _find_window(TERM_TITLE):
            break
        time.sleep(0.2)
    else:
        process.kill()
        raise SystemExit("terminal window did not appear")
    time.sleep(0.8)
    output = CAPTURES / "terminal_target_smoke.mp4"
    ffmpeg = subprocess.Popen([
        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "warning", "-y",
        "-f", "gdigrab", "-framerate", "30", "-i", f"title={TERM_TITLE}",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "16",
        "-pix_fmt", "yuv420p", str(output),
    ])
    time.sleep(1.2)
    go_file.write_text("go", encoding="ascii")
    deadline = time.time() + 60
    while time.time() < deadline and not done_file.exists():
        time.sleep(0.25)
    time.sleep(1.0)
    ffmpeg.terminate()
    try:
        ffmpeg.wait(timeout=15)
    except subprocess.TimeoutExpired:
        ffmpeg.kill()
    if process.poll() is None:
        process.terminate()
    if not output.is_file():
        raise SystemExit("terminal capture failed")
    print(f"terminal clip: {output} {_ffprobe_duration(output):.2f} s")
    return 0


# --------------------------------------------------------------------------- #
# compose
# --------------------------------------------------------------------------- #

ASS_HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Caption,Segoe UI Semibold,42,&H00FFFFFF,&H000000FF,&H00000000,&HFF000000,0,0,0,0,100,100,0,0,1,2.8,0,2,70,70,52,1
Style: LabelLive,Segoe UI Semibold,27,&H00A0E8B8,&H000000FF,&H00000000,&HFF000000,0,0,0,0,100,100,0,0,1,2.6,0,8,40,40,26,1
Style: LabelHost,Segoe UI Semibold,27,&H00E8C070,&H000000FF,&H00000000,&HFF000000,0,0,0,0,100,100,0,0,1,2.6,0,8,40,40,26,1
Style: LabelStored,Segoe UI Semibold,27,&H0068C8F0,&H000000FF,&H00000000,&HFF000000,0,0,0,0,100,100,0,0,1,2.6,0,8,40,40,26,1
Style: LabelQemu,Segoe UI Semibold,27,&H00C8A0F0,&H000000FF,&H00000000,&HFF000000,0,0,0,0,100,100,0,0,1,2.6,0,8,40,40,26,1
Style: LabelRule,Segoe UI Semibold,27,&H00C8A0F0,&H000000FF,&H00000000,&HFF000000,0,0,0,0,100,100,0,0,1,2.6,0,8,40,40,26,1
Style: LabelInfo,Segoe UI Semibold,27,&H00E0E0E0,&H000000FF,&H00000000,&HFF000000,0,0,0,0,100,100,0,0,1,2.6,0,8,40,40,26,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

def _read_voice() -> dict[str, Any]:
    path = MEDIA / "voice.json"
    if not path.is_file():
        raise SystemExit("run `rl_demo.py voice` first")
    return json.loads(path.read_text(encoding="utf-8"))


def _manifest() -> dict[str, Any]:
    path = MEDIA / "manifest.json"
    if not path.is_file():
        raise SystemExit("missing artifacts/media/manifest.json")
    return json.loads(path.read_text(encoding="utf-8"))


def _probe_source(path: Path) -> float:
    return _ffprobe_duration(path)


def _probe_size(path: Path) -> tuple[int, int]:
    result = _run([
        "ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x", str(path),
    ])
    width, _, height = result.stdout.strip().partition("x")
    return int(width), int(height)


def _segment(
    out: Path,
    *,
    kind: str,
    source: Path,
    duration: float,
    start: float = 0.0,
    speed: float = 1.0,
    zoom: bool = False,
    crop: str | None = None,
) -> None:
    if duration <= 0:
        raise SystemExit(f"zero duration for {source.name}")
    if kind == "image":
        if zoom:
            frames = max(1, int(round(duration * FPS)))
            vf = (
                f"zoompan=z='min(1.05,1+0.05*on/{frames})':"
                f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
                f"d=1:s={W}x{H}:fps={FPS},format=yuv420p,"
                f"trim=duration={duration:.3f},setpts=PTS-STARTPTS"
            )
        else:
            # Cards are rendered at 1920x1080; scaling them again only softens
            # the text.  Only resize when the source really is another size.
            prefix = "" if _probe_size(source) == (W, H) else f"scale={W}:{H}:flags=lanczos,"
            vf = (f"{prefix}fps={FPS},format=yuv420p,"
                  f"trim=duration={duration:.3f},setpts=PTS-STARTPTS")
        args = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                "-loop", "1", "-framerate", str(FPS), "-i", str(source),
                "-vf", vf, "-t", f"{duration:.3f}",
                "-c:v", "libx264", "-preset", "slow", "-crf", "12",
                "-pix_fmt", "yuv420p", "-an", str(out)]
    elif kind == "clip":
        if speed <= 0:
            raise SystemExit("speed must be positive")
        span = duration * speed
        available = max(0.0, _probe_source(source) - start)
        hold = max(0.0, span - available) / max(speed, 1e-6)
        vf = f"setpts=(PTS-STARTPTS)/{speed:.6f},fps={FPS},"
        if crop:
            vf += f"crop={crop},"
        # Native 1920x1080 clips are passed through untouched; the old blanket
        # scale/pad resampled them a second time and softened the UI text.
        if crop or _probe_size(source) != (W, H):
            vf += (
                f"scale={W}:{H}:force_original_aspect_ratio=decrease:flags=lanczos,"
                f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color=0x0b0e14,"
            )
        vf += "setsar=1"
        if hold > 0.01:
            vf += f",tpad=stop_mode=clone:stop_duration={hold:.3f}"
        vf += f",trim=duration={duration:.3f},setpts=PTS-STARTPTS"
        args = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                "-ss", f"{start:.3f}", "-t", f"{min(span, available):.3f}",
                "-i", str(source), "-vf", vf, "-t", f"{duration:.3f}",
                "-r", str(FPS), "-c:v", "libx264", "-preset", "slow",
                "-crf", "12", "-pix_fmt", "yuv420p", "-an", str(out)]
    else:
        raise SystemExit(f"unknown segment kind {kind}")
    _run(args, timeout=900)


def _compose_scene(scene: dict[str, Any], spec: dict[str, Any]) -> Path:
    target = float(scene["duration"])
    segments = spec.get("segments") or []
    if not segments:
        raise SystemExit(f"scene {scene['id']} has no segments")
    fixed = sum(float(item.get("duration", 0.0)) for item in segments[:-1])
    last_duration = target - fixed
    if last_duration <= 0:
        raise SystemExit(
            f"scene {scene['id']}: fixed segments {fixed:.2f}s exceed target {target:.2f}s"
        )
    work = WORK / "scenes" / scene["id"]
    work.mkdir(parents=True, exist_ok=True)
    parts: list[Path] = []
    for index, item in enumerate(segments):
        duration = float(item.get("duration", last_duration)) if index < len(segments) - 1 else last_duration
        out = work / f"{index:02d}.mp4"
        _segment(
            out,
            kind=item["type"],
            source=(MEDIA / item["path"]) if not Path(item["path"]).is_absolute() else Path(item["path"]),
            duration=duration,
            start=float(item.get("start", 0.0)),
            speed=float(item.get("speed", 1.0)),
            zoom=bool(item.get("zoom", False)),
            crop=item.get("crop"),
        )
        parts.append(out)
    concat = work / "concat.txt"
    concat.write_text("".join(f"file '{part.as_posix()}'\n" for part in parts), encoding="utf-8")
    scene_out = work / "scene.mp4"
    _run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-f", "concat",
          "-safe", "0", "-i", str(concat), "-c", "copy", str(scene_out)], timeout=300)
    actual = _ffprobe_duration(scene_out)
    if abs(actual - target) > 0.08:
        raise SystemExit(
            f"scene {scene['id']} duration {actual:.3f}s does not match audio {target:.3f}s"
        )
    print(f"scene {scene['id']:<16} {target:7.3f}s  {spec.get('note', '')}")
    return scene_out


def _cue_texts(voice: dict[str, Any], manifest: dict[str, Any]) -> list[dict[str, Any]]:
    """Return narration cues; cut/speed notes stay in the production docs."""
    return [{**cue, "display": cue["text"]} for cue in voice["cues"]]


def _write_ass(voice: dict[str, Any], manifest: dict[str, Any]) -> None:
    events: list[str] = []
    for scene in voice["scenes"]:
        if scene.get("label"):
            style = scene.get("label_style") or "LabelInfo"
            start = float(scene["start"])
            end = start + float(scene["duration"]) - 0.05
            events.append(
                f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},{style},,0,0,0,,"
                f"{{\\an8\\pos(960,22)}}{scene['label']}"
            )
    for cue in _cue_texts(voice, manifest):
        ass_text = "\\N".join(_wrap(cue["display"], width=64))
        events.append(
            f"Dialogue: 0,{_ass_time(cue['start'])},{_ass_time(cue['end'])},Caption,,0,0,0,,{ass_text}"
        )
    ASS_FILE.write_text(ASS_HEADER + "\n".join(events) + "\n", encoding="utf-8")


def _write_srt(voice: dict[str, Any], manifest: dict[str, Any]) -> None:
    lines: list[str] = []
    for index, cue in enumerate(_cue_texts(voice, manifest), start=1):
        lines.extend([
            str(index),
            f"{_srt_time(cue['start'])} --> {_srt_time(cue['end'])}",
            "\n".join(_wrap(cue["display"], width=64)),
            "",
        ])
    FINAL_SRT.write_text("\n".join(lines), encoding="utf-8")


def compose() -> int:
    """Build the final video from the recorded clips and the generated audio."""
    if not FINAL_MP4.parent.is_dir():
        FINAL_MP4.parent.mkdir(parents=True)
    voice = _read_voice()
    manifest = _manifest()
    specs = manifest.get("scenes", {})
    scene_paths: list[Path] = []
    for scene in voice["scenes"]:
        spec = specs.get(scene["id"])
        if not spec:
            raise SystemExit(f"manifest has no visual for {scene['id']}")
        scene_paths.append(_compose_scene(scene, spec))

    concat = WORK / "video-concat.txt"
    concat.parent.mkdir(parents=True, exist_ok=True)
    concat.write_text("".join(f"file '{part.as_posix()}'\n" for part in scene_paths), encoding="utf-8")
    silent = WORK / "video-silent.mp4"
    _run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-f", "concat",
          "-safe", "0", "-i", str(concat), "-c", "copy", str(silent)], timeout=600)

    _write_ass(voice, manifest)
    _write_srt(voice, manifest)

    burned = WORK / "video-burned.mp4"
    duration = float(voice["total_seconds"])
    ass_path = ASS_FILE.relative_to(ROOT).as_posix()
    vf = (
        f"ass={ass_path},"
        f"fade=t=in:st=0:d=0.4,fade=t=out:st={max(0.0, duration - 0.6):.2f}:d=0.6"
    )
    _run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(silent),
          "-vf", vf, "-c:v", "libx264", "-preset", "slow", "-crf", "12",
          "-pix_fmt", "yuv420p", "-an", str(burned)], timeout=1800)

    voice_wav = VOICE / "narration.wav"
    _run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
          "-i", str(burned), "-i", str(voice_wav),
          "-map", "0:v:0", "-map", "1:a:0",
          "-af", "loudnorm=I=-16:TP=-1.5:LRA=7",
          "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", "-ar", "48000",
          "-ac", "1", "-movflags", "+faststart", "-shortest", str(FINAL_MP4)],
         timeout=600)
    print(f"wrote {FINAL_MP4} ({_ffprobe_duration(FINAL_MP4):.2f} s)")
    return 0


# --------------------------------------------------------------------------- #
# verify
# --------------------------------------------------------------------------- #

def verify() -> int:
    """Check duration/resolution/codecs, extract stills, print hashes."""
    if not FINAL_MP4.is_file():
        raise SystemExit("final video missing; run compose")
    info = _ffprobe_stream(FINAL_MP4)
    streams = info.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video" or "width" in s), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio" or "sample_rate" in s), None)
    duration = float(info["format"]["duration"])
    print(f"duration: {duration:.3f} s")
    if video:
        print(f"video: {video.get('codec_name')} {video.get('width')}x{video.get('height')} @ {video.get('r_frame_rate')}")
    if audio:
        print(f"audio: {audio.get('codec_name')} {audio.get('sample_rate')} Hz {audio.get('channels')} ch")
    problems = []
    if not 160 <= duration <= 175:
        problems.append("duration outside 160-175 s")
    if not video or video.get("width") != W or video.get("height") != H:
        problems.append("video is not 1920x1080")
    if not video or video.get("codec_name") != "h264":
        problems.append("video codec is not h264")
    if not audio or audio.get("codec_name") != "aac":
        problems.append("audio codec is not aac")
    stills = WORK / "stills"
    stills.mkdir(parents=True, exist_ok=True)
    # One still per narrated scene, taken a little after its label appears and
    # before the caption of the last sentence ends.  This covers every live
    # dashboard segment, the timeline, the QEMU receipt and both end cards.
    voice = _read_voice()
    picks: list[tuple[str, float]] = []
    for index, scene in enumerate(voice.get("scenes", [])):
        start = float(scene["start"])
        length = float(scene["duration"])
        picks.append((f"scene_{index:02d}_{scene['id']}", start + min(4.0, length / 2)))
    picks.append(("timeline_early", next(
        (float(scene["start"]) + 2.0 for scene in voice["scenes"] if scene["id"] == "05_timeline"
         and scene["duration"] > 2.0), duration * 0.4)))
    for index, (name, seconds) in enumerate(picks):
        _run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
              "-ss", f"{seconds:.2f}", "-i", str(FINAL_MP4), "-frames:v", "1",
              str(stills / f"{index:02d}_{name}.png")])
    print(f"stills: {stills} ({len(picks)} frames)")
    print(f"sha256 mp4: {_sha256(FINAL_MP4)}")
    print(f"sha256 srt: {_sha256(FINAL_SRT) if FINAL_SRT.is_file() else 'missing'}")
    if problems:
        for item in problems:
            print(f"CHECK FAILED: {item}")
        return 2
    print("CHECK PASS: duration, resolution, codecs")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("voice", "cards", "terminal", "compose", "verify"))
    args = parser.parse_args(argv)
    return {"voice": voice, "cards": cards, "terminal": terminal,
            "compose": compose, "verify": verify}[args.stage]()


if __name__ == "__main__":
    raise SystemExit(main())
