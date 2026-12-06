"""Synthesize narration units with Kokoro (local, offline, ONNX).

Runs inside the separate TTS virtual environment, not the project venv:

    %LOCALAPPDATA%\\ResilienceLab\\tts\\venv\\Scripts\\python.exe scripts/rl_demo_tts.py UNITS.json

``UNITS.json`` is ``{"voice": str, "speed": float, "model": path, "voices": path,
"units": [{"id": str, "text": str, "wav": path}]}``.  Each unit is written as a
24 kHz mono 16-bit PCM WAV; the caller resamples.  Nothing is sent over the
network.  Kokoro-82M is Apache-2.0; ``kokoro-onnx`` is MIT.  The voice is a
synthetic model voice, not a clone of a real person.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: rl_demo_tts.py UNITS.json", file=sys.stderr)
        return 64
    spec = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    import soundfile as sf
    from kokoro_onnx import Kokoro

    engine = Kokoro(spec["model"], spec["voices"])
    for unit in spec["units"]:
        samples, rate = engine.create(
            unit["text"], voice=spec["voice"], speed=float(spec["speed"]), lang="en-us"
        )
        out = Path(unit["wav"])
        out.parent.mkdir(parents=True, exist_ok=True)
        sf.write(str(out), samples, rate, subtype="PCM_16")
        print(f"{unit['id']} {len(samples) / rate:.2f}s", flush=True)
    print(f"SYNTHESIZED {len(spec['units'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
