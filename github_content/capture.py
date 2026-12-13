from __future__ import annotations

import os
import subprocess
from pathlib import Path


def record_desktop(project_dir: Path, output: str, seconds: int, fps: int = 60) -> Path:
    if os.name != "nt":
        raise RuntimeError("Desktop capture currently requires Windows FFmpeg gdigrab")
    if not 1 <= seconds <= 600 or not 15 <= fps <= 60:
        raise ValueError("Recording duration must be 1..600 seconds and frame rate 15..60")
    root = project_dir.resolve()
    target = (root / output).resolve()
    if root not in target.parents or target.suffix.lower() not in {".mkv", ".mp4"}:
        raise ValueError("Recording output must be an MKV or MP4 file inside the project")
    target.parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run([os.environ.get("FFMPEG", "ffmpeg"), "-hide_banner", "-y", "-f", "gdigrab", "-draw_mouse", "1", "-framerate", str(fps), "-i", "desktop", "-t", str(seconds), "-an", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "15", "-pix_fmt", "yuv420p", str(target)], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode or not target.is_file() or target.stat().st_size == 0:
        raise RuntimeError((result.stderr or result.stdout or "FFmpeg did not create a recording")[-3000:])
    return target
