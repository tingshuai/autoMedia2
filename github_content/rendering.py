from __future__ import annotations

import json
import hashlib
import os
import re
import subprocess
import time
import unicodedata
from fractions import Fraction
from pathlib import Path

from .models import RenderManifest

FFMPEG = os.environ.get("FFMPEG", "ffmpeg")
FFPROBE = os.environ.get("FFPROBE", "ffprobe")
FONT = os.environ.get("FONT", r"C:\Windows\Fonts\msyh.ttc")


class RenderError(RuntimeError):
    pass


def _inside(root: Path, relative: str) -> Path:
    candidate = (root / relative).resolve()
    if candidate == root.resolve() or root.resolve() not in candidate.parents:
        raise ValueError(f"Asset path must stay inside the project: {relative}")
    if not candidate.is_file():
        raise ValueError(f"Asset file does not exist: {relative}")
    return candidate


def _ffpath(path: Path) -> str:
    return path.resolve().as_posix().replace(":", r"\:").replace("'", r"\'")


def _run(args: list[str]) -> subprocess.CompletedProcess:
    proc = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode:
        raise RenderError((proc.stderr or proc.stdout)[-5000:])
    return proc


def probe_video(path: Path) -> dict:
    proc = _run([FFPROBE, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)])
    return json.loads(proc.stdout)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def render(project_dir: Path, manifest_path: Path) -> dict:
    render_started = time.monotonic()
    project_dir = project_dir.resolve()
    manifest_path = manifest_path.resolve()
    if project_dir not in manifest_path.parents:
        raise ValueError("Render manifest must be inside the project")
    manifest = RenderManifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))
    if not manifest.source_plan or not manifest.asset_map:
        raise ValueError("Render manifests must be generated from a storyboard and reviewed asset map")
    for source_name, source_hash in ((manifest.source_plan, manifest.source_plan_sha256), (manifest.asset_map, manifest.asset_map_sha256)):
        if not source_name or not source_hash:
            raise ValueError("Manifest plan/map provenance requires both a path and SHA-256 digest")
        source_file = _inside(project_dir, source_name)
        if _sha256(source_file) != source_hash:
            raise ValueError(f"Render manifest provenance changed since generation: {source_name}")
    total_duration = sum(shot.duration_seconds for shot in manifest.shots)
    if not 30 <= total_duration <= 90:
        raise ValueError("Final video duration must be between 30 and 90 seconds")
    evidence_doc = project_dir / "research" / "repository.json"
    if not evidence_doc.is_file():
        raise ValueError("Missing research/repository.json; renders require verified evidence provenance")
    evidence = json.loads(evidence_doc.read_text(encoding="utf-8"))
    evidence_by_id = {item["id"]: item for item in evidence.get("evidence", [])}
    root = project_dir.resolve()
    for shot in manifest.shots:
        if any(focus < 0 or focus > 1 for focus in shot.focus):
            raise ValueError(f"{shot.shot_id}: focus coordinates must be normalized to 0..1")
        unknown = set(shot.evidence_ids) - set(evidence_by_id)
        unverified = [eid for eid in shot.evidence_ids if eid in evidence_by_id and evidence_by_id[eid].get("verification") != "verified"]
        if unknown or unverified:
            raise ValueError(f"{shot.shot_id}: evidence IDs must exist and be verified (unknown={sorted(unknown)}, unverified={sorted(unverified)})")
        source_path = _inside(root, shot.source)
        if shot.asset_rights == "unknown" or not shot.rights_source.strip():
            raise ValueError(f"{shot.shot_id}: footage requires a rights declaration and source")
        if not shot.source_sha256:
            raise ValueError(f"{shot.shot_id}: source footage SHA-256 is required")
        if _sha256(source_path) != shot.source_sha256:
            raise ValueError(f"{shot.shot_id}: source footage changed since manifest generation")
    if manifest.music:
        _inside(root, manifest.music)
        if manifest.music_rights not in {"original", "authorized"}:
            raise ValueError("Music requires an original or authorized rights declaration")
    if manifest.voiceover:
        _inside(root, manifest.voiceover)
    if manifest.cover_second >= total_duration:
        raise ValueError("Cover timestamp must be inside the finished video")
    output = (root / manifest.output).resolve()
    if root not in output.parents or output.suffix.lower() != ".mp4":
        raise ValueError("Output must be an MP4 path inside the project")
    work = root / ".workflow" / "render" / re.sub(r"[^a-zA-Z0-9_-]", "_", output.stem)
    work.mkdir(parents=True, exist_ok=True)
    segments = []
    subtitles = []
    elapsed = 0.0
    for index, shot in enumerate(manifest.shots):
        raw = _inside(root, shot.source)
        props = probe_video(raw)
        video = next((s for s in props.get("streams", []) if s.get("codec_type") == "video"), None)
        if not video:
            raise ValueError(f"{shot.source} has no video stream")
        raw_duration = float(props.get("format", {}).get("duration", 0))
        if shot.source_start + shot.duration_seconds > raw_duration + 0.05:
            raise ValueError(f"{shot.shot_id}: requested clip ends after the recording ({raw_duration:.2f}s)")
        caption_file = work / f"caption-{index:03}.txt"
        wrapped_caption = _wrap_caption(shot.caption, 900, 48)
        caption_file.write_text(wrapped_caption, encoding="utf-8")
        brand_file = work / "brand.txt"
        brand_file.write_text(manifest.brand, encoding="utf-8")
        vf = (
            f"scale=1080:1920:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop=1080:1920:x='(iw-ow)*{shot.focus[0]}':y='(ih-oh)*{shot.focus[1]}',"
            f"fps=60,setsar=1,{_drawtext(caption_file, 'h-390', 48)}"
        )
        if manifest.brand:
            vf += f",{_drawtext(brand_file, 80, 34)}"
        segment = work / f"segment-{index:03}.mp4"
        _run([FFMPEG, "-hide_banner", "-y", "-ss", str(shot.source_start), "-i", str(raw), "-t", str(shot.duration_seconds), "-an", "-vf", vf, "-c:v", "libx264", "-preset", "ultrafast", "-crf", "18", "-pix_fmt", "yuv420p", "-r", "60", str(segment)])
        segments.append(segment)
        subtitle_text = shot.narration or shot.caption
        if subtitle_text:
            subtitles.append(_srt_time(elapsed) + " --> " + _srt_time(elapsed + shot.duration_seconds) + "\n" + _wrap_caption(subtitle_text, 900, 48))
        elapsed += shot.duration_seconds
    concat_file = work / "concat.txt"
    concat_file.write_text("".join(f"file '{p.as_posix()}'\n" for p in segments), encoding="utf-8")
    output.parent.mkdir(parents=True, exist_ok=True)
    args = [FFMPEG, "-hide_banner", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_file)]
    if manifest.voiceover:
        args += ["-i", str(_inside(root, manifest.voiceover))]
    if manifest.music:
        args += ["-stream_loop", "-1", "-i", str(_inside(root, manifest.music))]
    if not manifest.voiceover and not manifest.music:
        args += ["-f", "lavfi", "-t", str(total_duration), "-i", "anullsrc=r=48000:cl=stereo"]
    args += ["-map", "0:v:0"]
    audio_inputs = []
    if manifest.voiceover:
        audio_inputs.append("[1:a]volume=1.0,apad,atrim=duration=" + str(total_duration) + "[voice]")
    if manifest.music:
        ix = 2 if manifest.voiceover else 1
        audio_inputs.append(f"[{ix}:a]volume=0.14,atrim=duration={total_duration}[music]")
    if len(audio_inputs) == 2:
        filter_complex = ";".join(audio_inputs) + ";[voice][music]amix=inputs=2:duration=longest:dropout_transition=0[aout]"
        args += ["-filter_complex", filter_complex, "-map", "[aout]"]
    elif len(audio_inputs) == 1:
        args += ["-filter_complex", audio_inputs[0], "-map", "[voice]" if manifest.voiceover else "[music]"]
    args += ["-t", str(total_duration), "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", "-r", "60"]
    if audio_inputs:
        args += ["-c:a", "aac", "-b:a", "192k"]
    else:
        # Always produce an audio track; generated silence keeps platform exports consistent.
        args += ["-map", "1:a:0", "-c:a", "aac", "-b:a", "192k"]
    args += ["-movflags", "+faststart", str(output)]
    _run(args)
    subtitle_path = root / "subtitles" / f"{output.stem}.srt"
    subtitle_path.parent.mkdir(parents=True, exist_ok=True)
    subtitle_path.write_text("\n\n".join(f"{i+1}\n{s}" for i, s in enumerate(subtitles)) + ("\n" if subtitles else ""), encoding="utf-8")
    cover_path = root / "covers" / f"{output.stem}.jpg"
    cover_path.parent.mkdir(parents=True, exist_ok=True)
    _run([FFMPEG, "-hide_banner", "-y", "-ss", str(manifest.cover_second), "-i", str(output), "-frames:v", "1", "-vf", "scale=1080:1440:force_original_aspect_ratio=increase,crop=1080:1440", "-q:v", "2", str(cover_path)])
    report = quality_check(output)
    if report["errors"]:
        raise RenderError("Rendered video did not pass technical QA: " + "; ".join(report["errors"]))
    report.update({"subtitle": subtitle_path.relative_to(root).as_posix(), "cover": cover_path.relative_to(root).as_posix(), "source_shots": [s.shot_id for s in manifest.shots], "evidence_ids": sorted({eid for s in manifest.shots for eid in s.evidence_ids}), "rights_review": [{"shot_id": s.shot_id, "source": s.source, "source_sha256": s.source_sha256, "asset_rights": s.asset_rights, "rights_source": s.rights_source} for s in manifest.shots], "source_plan": manifest.source_plan, "source_plan_sha256": manifest.source_plan_sha256, "asset_map": manifest.asset_map, "asset_map_sha256": manifest.asset_map_sha256})
    report.update({"render_duration_ms": round((time.monotonic() - render_started) * 1000), "render_bytes": output.stat().st_size,
                   "voiceover": manifest.voiceover, "music": manifest.music, "music_rights": manifest.music_rights})
    sheet_path = root / "qa" / "framecheck" / f"{output.stem}-contact-sheet.jpg"
    create_contact_sheet(output, sheet_path)
    report["contact_sheet"] = sheet_path.relative_to(root).as_posix()
    scene_report = scene_audit(output, root / "qa" / "scenes")
    report["scene_audit"] = scene_report
    qa_path = root / "qa" / f"technical-{output.stem}.json"
    qa_path.parent.mkdir(parents=True, exist_ok=True)
    qa_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def _drawtext(text_file: Path, y: str, size: int) -> str:
    return f"drawtext=fontfile='{_ffpath(Path(FONT))}':textfile='{_ffpath(text_file)}':fontcolor=white:fontsize={size}:borderw=3:bordercolor=black:shadowcolor=black@0.7:shadowx=2:shadowy=3:x=(w-text_w)/2:y={y}:box=1:boxcolor=black@0.42:boxborderw=18:fix_bounds=1"


def _wrap_caption(text: str, max_pixels: int, font_size: int) -> str:
    """Wrap Chinese/Latin captions to stay within a portrait safe area."""
    lines: list[str] = []
    line = ""
    width = 0.0
    limit = max_pixels / font_size
    for paragraph in text.splitlines() or [text]:
        for char in paragraph:
            char_width = 1.0 if unicodedata.east_asian_width(char) in {"F", "W", "A"} else 0.55
            if line and width + char_width > limit:
                lines.append(line.rstrip())
                line, width = "", 0.0
            line += char
            width += char_width
        if line:
            lines.append(line.rstrip())
            line, width = "", 0.0
    return "\n".join(lines)


def _srt_time(seconds: float) -> str:
    ms = round(seconds * 1000)
    h, ms = divmod(ms, 3_600_000); m, ms = divmod(ms, 60_000); s, ms = divmod(ms, 1000)
    return f"{h:02}:{m:02}:{s:02},{ms:03}"


def quality_check(path: Path) -> dict:
    data = probe_video(path)
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    duration = float((data.get("format") or {}).get("duration", 0))
    fps = 0.0
    if video:
        try:
            fps = float(Fraction(video.get("avg_frame_rate", "0/1")))
        except (ValueError, ZeroDivisionError):
            pass
    errors = []
    if not video:
        errors.append("missing video stream")
    else:
        if (video.get("width"), video.get("height")) != (1080, 1920): errors.append("video must be 1080x1920")
        if video.get("codec_name") != "h264": errors.append("video codec must be H.264")
        if fps < 29: errors.append("frame rate must be at least 29 fps")
    if not 30 <= duration <= 90: errors.append("duration must be 30..90 seconds")
    if not audio or audio.get("codec_name") != "aac": errors.append("AAC audio track is required")
    signal = subprocess.run([FFMPEG, "-hide_banner", "-i", str(path), "-vf", "blackdetect=d=0.5:pix_th=0.08,freezedetect=n=-42dB:d=2.0", "-an", "-f", "null", os.devnull], capture_output=True, text=True, encoding="utf-8", errors="replace")
    logs = signal.stderr
    black = [line.strip() for line in logs.splitlines() if "black_start:" in line]
    frozen = [line.strip() for line in logs.splitlines() if "freeze_start:" in line]
    warnings = []
    if signal.returncode != 0:
        warnings.append("black/freeze signal analysis failed")
    if black:
        warnings.append("black frames detected; inspect timestamps")
    if frozen:
        warnings.append("frozen frames detected; inspect timestamps")
    return {"file": path.name, "duration_seconds": round(duration, 3), "width": video and video.get("width"), "height": video and video.get("height"), "fps": fps, "video_codec": video and video.get("codec_name"), "audio_codec": audio and audio.get("codec_name"), "errors": errors, "warnings": warnings, "black_segments": black, "freeze_segments": frozen, "visual_review_required": True}


def create_contact_sheet(video_path: Path, output_path: Path) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    _run([FFMPEG, "-hide_banner", "-y", "-i", str(video_path), "-vf", "fps=1/2,scale=270:-2:flags=lanczos,tile=4x4", "-frames:v", "1", "-q:v", "3", str(output_path)])
    return output_path


def scene_audit(video_path: Path, output_dir: Path, threshold: float = 0.15, max_frames: int = 60) -> dict:
    """Extract scene-change keyframes once per exact video hash for efficient human review."""
    if not 0.05 <= threshold <= 0.95 or not 1 <= max_frames <= 120:
        raise ValueError("Scene threshold must be 0.05..0.95 and max_frames 1..120")
    video_hash = _sha256(video_path)
    digest_dir = output_dir / f"{video_path.stem}-{video_hash[:12]}-t{threshold:.2f}-n{max_frames}"
    manifest_path = digest_dir / "scene-audit.json"
    if manifest_path.is_file():
        try:
            cached = json.loads(manifest_path.read_text(encoding="utf-8"))
            if (cached.get("schema_version") == 3 and cached.get("video_sha256") == video_hash and cached.get("threshold") == threshold
                    and cached.get("keyframes") and "FFmpeg scene-change extraction failed" not in cached.get("warnings", [])
                    and all((digest_dir / Path(item["path"]).name).is_file()
                            and _sha256(digest_dir / Path(item["path"]).name) == item["sha256"]
                            for item in cached.get("keyframes", []))):
                return {**cached, "cached": True}
        except (OSError, ValueError, KeyError, json.JSONDecodeError):
            pass
    digest_dir.mkdir(parents=True, exist_ok=True)
    # This hash-and-parameter keyed folder contains only generated QA keyframes.
    for stale_frame in digest_dir.glob("scene-*.jpg"):
        stale_frame.unlink()
    frame_pattern = digest_dir / "scene-%03d.jpg"
    expression = f"select='gt(scene,{threshold})',showinfo,scale=480:-2:flags=lanczos"
    result = subprocess.run([FFMPEG, "-hide_banner", "-y", "-i", str(video_path), "-vf", expression,
                             "-fps_mode", "vfr", "-frames:v", str(max_frames), "-q:v", "4", str(frame_pattern)],
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    timestamps = [float(value) for value in re.findall(r"pts_time:([0-9]+(?:\.[0-9]+)?)", result.stderr)]
    frames = []
    for path in sorted(digest_dir.glob("scene-*.jpg")):
        frames.append({"path": path.name, "sha256": _sha256(path), "bytes": path.stat().st_size})
    selection_method = "scene_change"
    both_failed = False
    if result.returncode or not frames:
        for path in digest_dir.glob("scene-*.jpg"):
            path.unlink()
        fallback_expression = f"fps=1/5,showinfo,scale=480:-2:flags=lanczos"
        fallback = subprocess.run([FFMPEG, "-hide_banner", "-y", "-i", str(video_path), "-vf", fallback_expression,
                                   "-frames:v", str(max_frames), "-q:v", "4", str(frame_pattern)],
                                 capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
        fallback_times = [float(value) for value in re.findall(r"pts_time:([0-9]+(?:\.[0-9]+)?)", fallback.stderr)]
        frames = [{"path": path.name, "sha256": _sha256(path), "bytes": path.stat().st_size}
                  for path in sorted(digest_dir.glob("scene-*.jpg"))]
        if fallback.returncode == 0 and frames:
            selection_method = "fixed_interval_fallback"
            timestamps = []
            review_frame_times = fallback_times[:max_frames]
        else:
            both_failed = True
            review_frame_times = []
    else:
        review_frame_times = timestamps[:max_frames]
    duplicates = {}
    for frame in frames:
        duplicates.setdefault(frame["sha256"], []).append(frame["path"])
    duplicate_groups = [paths for paths in duplicates.values() if len(paths) > 1]
    warnings = []
    if both_failed:
        warnings.append("FFmpeg scene-change and fixed-interval keyframe extraction failed")
    if selection_method == "fixed_interval_fallback" and (not result.returncode or "No filtered frames" in result.stderr):
        warnings.append("No scene changes exceeded the threshold; fixed-interval review frames were sampled")
    elif selection_method == "fixed_interval_fallback":
        warnings.append("Scene detection failed; fixed-interval review frames were sampled instead")
    if not frames and result.returncode:
        warnings.append("FFmpeg scene-change extraction failed")
    if not frames and not result.returncode:
        warnings.append("No scene-change keyframes exceeded the configured threshold")
    if duplicate_groups:
        warnings.append("Identical extracted scene keyframes detected; inspect repeated shots")
    report = {"schema_version": 3, "video": video_path.name, "video_sha256": video_hash,
              "threshold": threshold, "max_frames": max_frames,
              "selection_method": selection_method,
              "scene_change_count": len(timestamps), "scene_timestamps_seconds": timestamps[:max_frames],
              "review_frame_times_seconds": review_frame_times,
              "keyframes": frames, "duplicate_frame_groups": duplicate_groups,
              "warnings": warnings, "cached": False,
              "keyframes_dir": (Path(output_dir.name) / digest_dir.resolve().relative_to(output_dir.resolve())).as_posix(),
              "report_path": (Path(output_dir.name) / manifest_path.resolve().relative_to(output_dir.resolve())).as_posix()}
    manifest_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report
