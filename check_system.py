import importlib.util
import os
import shutil
from pathlib import Path


def yesno(value):
    return "OK" if value else "MISSING"


print("Python packages:")
for package in ["flask", "openai", "requests", "cairosvg", "dotenv"]:
    print(f"  {package:12} {yesno(importlib.util.find_spec(package) is not None)}")

print("\nExecutables:")
for exe in [os.environ.get("FFMPEG_BIN", "ffmpeg"), os.environ.get("FFPROBE_BIN", "ffprobe"), os.environ.get("ESPEAK_BIN", "espeak")]:
    print(f"  {exe:12} {shutil.which(exe) or 'MISSING'}")

import tts_engine  # noqa: E402

print(f"  KOKORO_MODEL  {tts_engine.KOKORO_MODEL if Path(tts_engine.KOKORO_MODEL).is_file() else 'MISSING (scripts/download_kokoro.sh)'}")
print(f"  KOKORO_VOICES {tts_engine.KOKORO_VOICES if Path(tts_engine.KOKORO_VOICES).is_file() else 'MISSING (scripts/download_kokoro.sh)'}")

print("\nEnvironment:")
print("  NVIDIA_API_KEY", "SET" if os.environ.get("NVIDIA_API_KEY") else "MISSING")