from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import time
import unicodedata
from pathlib import Path

from .rendering import FFMPEG


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _norm(text: str) -> str:
    return "".join(c.lower() for c in text if unicodedata.category(c)[0] in {"L", "N"})


def _edit_distance(left: str, right: str) -> int:
    if len(left) < len(right):
        left, right = right, left
    previous = list(range(len(right) + 1))
    for i, a in enumerate(left, 1):
        current = [i]
        for j, b in enumerate(right, 1):
            current.append(min(current[-1] + 1, previous[j] + 1, previous[j - 1] + (a != b)))
        previous = current
    return previous[-1]


def _parse_srt_time(value: str) -> int:
    hours, minutes, seconds = value.replace(",", ".").split(":")
    return round(((int(hours) * 3600 + int(minutes) * 60) + float(seconds)) * 1000)


def _parse_srt(contents: str) -> list[dict]:
    segments = []
    for block in re.split(r"\r?\n\s*\r?\n", contents.strip()):
        lines = block.splitlines()
        if len(lines) < 3:
            continue
        match = re.fullmatch(r"(\d{2}:\d{2}:\d{2},\d{3})\s+-->\s+(\d{2}:\d{2}:\d{2},\d{3})", lines[1].strip())
        if match:
            segments.append({"start_ms": _parse_srt_time(match.group(1)), "end_ms": _parse_srt_time(match.group(2)), "text": " ".join(lines[2:]).strip()})
    return segments


def audit_audio(project_dir: Path, audio_file: str, model_file: str, output_file: str,
                language: str = "zh", expected_text_file: str | None = None,
                max_error_rate: float = 0.12, queue_seconds: int = 30) -> dict:
    """Transcribe locally with FFmpeg's whisper.cpp filter and compare expected narration."""
    root = project_dir.resolve()
    audio, output = (root / audio_file).resolve(), (root / output_file).resolve()
    model = Path(model_file).expanduser().resolve()
    if root not in audio.parents or not audio.is_file():
        raise ValueError("Audio input must be an existing file inside the project")
    if root not in output.parents or output.suffix.lower() != ".json":
        raise ValueError("Speech audit output must be a JSON file inside the project")
    if not model.is_file():
        raise ValueError("Whisper model file does not exist")
    if not 0 <= max_error_rate <= 1 or not 3 <= queue_seconds <= 120:
        raise ValueError("max_error_rate must be 0..1 and queue_seconds 3..120")
    expected = None
    if expected_text_file:
        expected_path = (root / expected_text_file).resolve()
        if root not in expected_path.parents or not expected_path.is_file():
            raise ValueError("Expected narration text must be an existing project file")
        expected = expected_path.read_text(encoding="utf-8").strip()
    request = hashlib.sha256()
    for component in (_file_sha256(audio).encode(), _file_sha256(model).encode(), (expected or "").encode("utf-8"), language.encode("utf-8"), str(max_error_rate).encode(), str(queue_seconds).encode()):
        request.update(len(component).to_bytes(8, "big")); request.update(component)
    request_hash = request.hexdigest()
    srt_output = output.with_name(output.stem + ".whisper.srt")
    if output.is_file() and srt_output.is_file():
        try:
            cached = json.loads(output.read_text(encoding="utf-8"))
            if cached.get("request_hash") == request_hash and cached.get("whisper_srt_sha256") == _file_sha256(srt_output):
                return {**cached, "cached": True, "duration_ms": 0}
        except (OSError, json.JSONDecodeError):
            pass
    filters = subprocess.run([FFMPEG, "-hide_banner", "-filters"], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if filters.returncode or not re.search(r"\bwhisper\s+A->A", filters.stdout):
        raise RuntimeError("The configured FFmpeg build does not expose the whisper.cpp audio filter")
    output.parent.mkdir(parents=True, exist_ok=True)
    destination = srt_output.relative_to(root).as_posix()
    model_arg = str(model).replace("\\", "/").replace(":", r"\:").replace("'", r"\'")
    expression = f"whisper=model='{model_arg}':language={language}:queue={queue_seconds}:destination={destination}:format=srt:use_gpu=0"
    started = time.monotonic()
    result = subprocess.run([FFMPEG, "-hide_banner", "-y", "-i", str(audio), "-vn", "-af", expression,
                             "-f", "null", os.devnull], cwd=str(root), capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=1800)
    if result.returncode or not srt_output.is_file():
        raise RuntimeError((result.stderr or result.stdout or "Whisper transcription did not produce output")[-4000:])
    segments = _parse_srt(srt_output.read_text(encoding="utf-8"))
    transcript = "".join(segment.get("text", "") for segment in segments).strip()
    if not segments or not transcript:
        raise RuntimeError("Whisper output contains no transcription segments")
    comparison = None
    if expected is not None:
        normalized_expected, normalized_transcript = _norm(expected), _norm(transcript)
        errors = _edit_distance(normalized_expected, normalized_transcript)
        rate = errors / max(1, len(normalized_expected))
        comparison = {"character_error_count": errors, "expected_characters": len(normalized_expected),
                      "character_error_rate": round(rate, 4), "max_error_rate": max_error_rate,
                      "requires_listening_and_caption_review": rate > max_error_rate}
    report = {
        "schema_version": 1, "provider": "FFmpeg whisper.cpp filter",
        "engine_license": "GPL components present in this FFmpeg build; Whisper source and weights are MIT",
        "model": model.name, "model_sha256": _file_sha256(model),
        "model_source": "https://huggingface.co/ggerganov/whisper.cpp", "model_license": "MIT",
        "language": language, "audio": audio.relative_to(root).as_posix(),
        "request_hash": request_hash, "cached": False,
        "audio_sha256": _file_sha256(audio), "whisper_srt_sha256": _file_sha256(srt_output),
        "output": output.relative_to(root).as_posix(), "whisper_srt": srt_output.relative_to(root).as_posix(),
        "duration_ms": round((time.monotonic() - started) * 1000),
        "transcript": transcript, "segments": segments, "comparison": comparison,
        "known_additional_api_cost_usd": 0,
    }
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def audit_subtitles(project_dir: Path, captions_file: str, speech_report_file: str,
                    output_file: str, max_error_rate: float = 0.12) -> dict:
    """Compare delivered captions with the local ASR transcript and validate their timeline."""
    root = project_dir.resolve()

    def inside(value: str) -> Path:
        path = (root / value).resolve()
        if root not in path.parents or not path.is_file():
            raise ValueError(f"Expected an existing project file: {value}")
        return path

    captions_path = inside(captions_file)
    speech_path = inside(speech_report_file)
    output = (root / output_file).resolve()
    if root not in output.parents or output.suffix.lower() != ".json":
        raise ValueError("Subtitle audit output must be a JSON file inside the project")
    if not 0 <= max_error_rate <= 1:
        raise ValueError("max_error_rate must be 0..1")
    captions = _parse_srt(captions_path.read_text(encoding="utf-8-sig"))
    if not captions:
        raise ValueError("Caption file contains no valid SRT entries")
    speech = json.loads(speech_path.read_text(encoding="utf-8"))
    transcript = speech.get("transcript", "")
    asr_segments = speech.get("segments", [])
    if not transcript or not asr_segments:
        raise ValueError("Speech audit must include a transcript and timestamped segments")
    errors = []
    previous_end = 0
    for index, segment in enumerate(captions, 1):
        if segment["end_ms"] <= segment["start_ms"]:
            errors.append(f"caption {index} has a non-positive duration")
        if segment["start_ms"] < previous_end:
            errors.append(f"caption {index} overlaps the preceding caption")
        if not segment["text"].strip():
            errors.append(f"caption {index} is empty")
        previous_end = max(previous_end, segment["end_ms"])
    caption_text = "".join(segment["text"] for segment in captions)
    normalized_caption, normalized_asr = _norm(caption_text), _norm(transcript)
    edit_count = _edit_distance(normalized_caption, normalized_asr)
    rate = edit_count / max(1, len(normalized_caption))
    # Require captions to cover most recognized speech time. This catches short or missing caption tracks.
    speech_start = min(segment["start_ms"] for segment in asr_segments)
    speech_end = max(segment["end_ms"] for segment in asr_segments)
    covered = sum(max(0, min(c["end_ms"], speech_end) - max(c["start_ms"], speech_start)) for c in captions)
    speech_span = max(1, speech_end - speech_start)
    coverage = min(1.0, covered / speech_span)
    if coverage < 0.8:
        errors.append("captions cover less than 80% of the recognized speech timeline")
    report = {
        "schema_version": 1,
        "captions": captions_path.relative_to(root).as_posix(),
        "speech_report": speech_path.relative_to(root).as_posix(),
        "captions_sha256": _file_sha256(captions_path),
        "speech_report_sha256": _file_sha256(speech_path),
        "caption_count": len(captions),
        "recognized_speech_span_ms": speech_span,
        "caption_timeline_coverage": round(coverage, 4),
        "character_error_count": edit_count,
        "caption_characters": len(normalized_caption),
        "character_error_rate": round(rate, 4),
        "max_error_rate": max_error_rate,
        "errors": errors,
        "requires_human_listening_and_visual_sync_review": True,
        "decision": "needs_review" if errors or rate > max_error_rate else "passed_automated_checks",
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report
