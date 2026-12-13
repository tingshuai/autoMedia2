from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
import time
import wave
from pathlib import Path


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _request_hash(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def _cached_metadata(output: Path, request_hash: str) -> dict | None:
    sidecar = output.with_suffix(".json")
    if not output.is_file() or not sidecar.is_file():
        return None
    try:
        metadata = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if metadata.get("request_hash") != request_hash or metadata.get("output_sha256") != _sha256_file(output):
        return None
    return {**metadata, "cached": True, "duration_ms": 0}


def synthesize_sapi(project_dir: Path, text_file: str, output_file: str, voice: str | None = None, rate: int = 0, volume: int = 100) -> dict:
    if os.name != "nt":
        raise RuntimeError("Windows SAPI TTS is only available on Windows")
    if not -10 <= rate <= 10 or not 0 <= volume <= 100:
        raise ValueError("SAPI rate must be -10..10 and volume 0..100")
    root = project_dir.resolve()
    source = (root / text_file).resolve()
    output = (root / output_file).resolve()
    if root not in source.parents or not source.is_file():
        raise ValueError("Narration text must be an existing file inside the project")
    if root not in output.parents or output.suffix.lower() != ".wav":
        raise ValueError("TTS output must be a WAV path inside the project")
    text = source.read_text(encoding="utf-8").strip()
    if not text:
        raise ValueError("Narration text is empty")
    request_hash = _request_hash({"provider": "Windows SAPI", "text": text, "voice": voice, "rate": rate, "volume": volume})
    cached = _cached_metadata(output, request_hash)
    if cached:
        return cached
    output.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    cfg = base64.b64encode(json.dumps({"voice": voice, "rate": rate, "volume": volume, "output": str(output), "text": text}, ensure_ascii=False).encode("utf-8")).decode("ascii")
    script = f"""
$ErrorActionPreference = 'Stop'
$cfg = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{cfg}')) | ConvertFrom-Json
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {{
  if ($cfg.voice) {{
    $names = @($s.GetInstalledVoices() | ForEach-Object {{ $_.VoiceInfo.Name }})
    if ($names -notcontains $cfg.voice) {{ throw "Voice not installed: $($cfg.voice). Installed voices: $($names -join ', ')" }}
    $s.SelectVoice($cfg.voice)
  }}
  $s.Rate = [int]$cfg.rate
  $s.Volume = [int]$cfg.volume
  $s.SetOutputToWaveFile($cfg.output)
  $s.Speak($cfg.text)
}} finally {{ $s.Dispose() }}
"""
    encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode or not output.is_file() or output.stat().st_size < 44:
        raise RuntimeError((result.stderr or result.stdout or "SAPI did not produce an audio file")[-3000:])
    with wave.open(str(output), "rb") as wav:
        duration = wav.getnframes() / wav.getframerate()
    metadata = {"provider": "Windows SAPI", "voice": voice or "system default", "rate": rate, "volume": volume, "text_file": source.relative_to(root).as_posix(), "output": output.relative_to(root).as_posix(), "bytes": output.stat().st_size, "output_sha256": _sha256_file(output), "duration_seconds": round(duration, 3), "duration_ms": round((time.monotonic() - started) * 1000), "request_hash": request_hash, "cached": False, "known_additional_api_cost_usd": 0}
    sidecar = output.with_suffix(".json")
    sidecar.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return metadata


def synthesize_piper(project_dir: Path, text_file: str, output_file: str,
                     python_executable: str | None = None, model_file: str | None = None,
                     config_file: str | None = None, extra_models_dir: str | None = None,
                     data_dir: str | None = None, model_card: str | None = None,
                     sentence_silence: float = 0.2, length_scale: float = 1.0) -> dict:
    """Run a configured local Piper installation with auditable model provenance."""
    root = project_dir.resolve()
    source, output = (root / text_file).resolve(), (root / output_file).resolve()
    if root not in source.parents or not source.is_file():
        raise ValueError("Narration text must be an existing file inside the project")
    if root not in output.parents or output.suffix.lower() != ".wav":
        raise ValueError("TTS output must be a WAV path inside the project")
    if not source.read_text(encoding="utf-8").strip():
        raise ValueError("Narration text is empty")
    python_executable = python_executable or os.environ.get("GITHUB_CONTENT_PIPER_PYTHON")
    model_file = model_file or os.environ.get("GITHUB_CONTENT_PIPER_MODEL")
    extra_models_dir = extra_models_dir or os.environ.get("GITHUB_CONTENT_PIPER_EXTRA_MODELS")
    data_dir = data_dir or os.environ.get("GITHUB_CONTENT_PIPER_DATA")
    if not all((python_executable, model_file, extra_models_dir, data_dir)):
        raise ValueError("Piper requires its Python runtime, model, extra-models directory, and data directory")
    model = Path(model_file).expanduser().resolve()
    config = Path(config_file).expanduser().resolve() if config_file else Path(str(model) + ".json")
    card = Path(model_card).expanduser().resolve() if model_card else model.with_name("MODEL_CARD")
    extras, data = Path(extra_models_dir).expanduser().resolve(), Path(data_dir).expanduser().resolve()
    if not model.is_file() or not config.is_file() or not card.is_file():
        raise ValueError("Piper model, config, and MODEL_CARD must exist; model license provenance is required")
    card_text = card.read_text(encoding="utf-8")
    if "## Dataset" not in card_text or "## Training" not in card_text:
        raise ValueError("Piper MODEL_CARD must include dataset and training provenance")
    if sentence_silence < 0 or sentence_silence > 3:
        raise ValueError("Sentence silence must be between zero and three seconds")
    if length_scale < 0.5 or length_scale > 2:
        raise ValueError("Piper length scale must be between 0.5 and 2")
    output.parent.mkdir(parents=True, exist_ok=True)
    model_sha256 = _sha256_file(model)
    config_sha256 = _sha256_file(config)
    request_hash = _request_hash({"provider": "piper", "text_sha256": _sha256_file(source), "model_sha256": model_sha256, "config_sha256": config_sha256, "card_sha256": _sha256_file(card), "sentence_silence": sentence_silence, "length_scale": length_scale})
    cached = _cached_metadata(output, request_hash)
    if cached:
        return cached
    hf_home = data / "hf-home"
    env = os.environ.copy()
    env.update({"HF_HOME": str(hf_home), "HF_HUB_CACHE": str(hf_home / "hub"), "HF_HUB_DISABLE_SYMLINKS_WARNING": "1"})
    command = [str(python_executable), "-m", "piper_tts", "--model", str(model), "--config", str(config),
               "--input-file", str(source), "--output-file", str(output), "--sentence-silence", str(sentence_silence),
               "--length-scale", str(length_scale), "--extra-models-dir", str(extras), "--data-dir", str(data)]
    started = time.monotonic()
    result = subprocess.run(command, cwd=str(root), env=env, capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=900)
    if result.returncode or not output.is_file() or output.stat().st_size < 44:
        raise RuntimeError((result.stderr or result.stdout or "Piper did not produce a WAV file")[-4000:])
    with wave.open(str(output), "rb") as wav:
        duration, sample_rate, channels = wav.getnframes() / wav.getframerate(), wav.getframerate(), wav.getnchannels()
    metadata = {
        "provider": "Piper local", "engine_package": "piper-tts", "model": model.name,
        "model_sha256": model_sha256,
        "model_card_sha256": _sha256_file(card), "config_sha256": config_sha256,
        "model_card": str(card),
        "dataset_license_line": next((line.strip() for line in card_text.splitlines() if "License:" in line), "not stated"),
        "training_provenance": next((line.strip() for line in card_text.splitlines() if "Finetuned" in line or "Trained" in line), "not stated"),
        "length_scale": length_scale, "sentence_silence": sentence_silence,
        "data_and_model_chain_review_required": True, "data_dir": str(data),
        "text_file": source.relative_to(root).as_posix(), "output": output.relative_to(root).as_posix(),
        "bytes": output.stat().st_size, "duration_seconds": round(duration, 3),
        "output_sha256": _sha256_file(output),
        "sample_rate_hz": sample_rate, "channels": channels,
        "duration_ms": round((time.monotonic() - started) * 1000), "known_additional_api_cost_usd": 0,
        "request_hash": request_hash, "cached": False,
    }
    output.with_suffix(".json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return metadata


def synthesize_melo(project_dir: Path, text_file: str, output_file: str,
                    python_executable: str | None = None, source_dir: str | None = None,
                    hf_home: str | None = None, config_file: str | None = None,
                    checkpoint_file: str | None = None, language: str = "ZH",
                    speaker: str = "ZH", speed: float = 1.0, seed: int = 42) -> dict:
    """Run an explicitly configured, offline MeloTTS installation."""
    root = project_dir.resolve()
    source = (root / text_file).resolve()
    output = (root / output_file).resolve()
    if root not in source.parents or not source.is_file():
        raise ValueError("Narration text must be an existing file inside the project")
    if root not in output.parents or output.suffix.lower() != ".wav":
        raise ValueError("TTS output must be a WAV path inside the project")
    if not source.read_text(encoding="utf-8").strip():
        raise ValueError("Narration text is empty")
    python_executable = python_executable or os.environ.get("GITHUB_CONTENT_MELO_PYTHON")
    source_dir = source_dir or os.environ.get("GITHUB_CONTENT_MELO_SOURCE")
    hf_home = hf_home or os.environ.get("GITHUB_CONTENT_MELO_HF_HOME")
    config_file = config_file or os.environ.get("GITHUB_CONTENT_MELO_CONFIG")
    checkpoint_file = checkpoint_file or os.environ.get("GITHUB_CONTENT_MELO_CHECKPOINT")
    if not all((python_executable, source_dir, hf_home, config_file, checkpoint_file)):
        raise ValueError("Melo requires configured Python, source, HF cache, config, and checkpoint paths")
    source_path, cache_path = Path(source_dir).expanduser().resolve(), Path(hf_home).expanduser().resolve()
    config_path, checkpoint_path = Path(config_file).expanduser().resolve(), Path(checkpoint_file).expanduser().resolve()
    if not source_path.is_dir() or not (source_path / "melo" / "api.py").is_file():
        raise ValueError("Melo source directory must contain melo/api.py")
    if not cache_path.is_dir() or not config_path.is_file() or not checkpoint_path.is_file():
        raise ValueError("Melo cache, config, and checkpoint must exist locally; downloads are not performed by this command")
    if language not in {"ZH", "EN", "EN_V2", "EN_NEWEST", "FR", "JP", "ES", "KR"}:
        raise ValueError("Unsupported Melo language")
    if not 0.5 <= speed <= 2.0:
        raise ValueError("Melo speed must be between 0.5 and 2.0")
    if not 0 <= seed <= 2**32 - 1:
        raise ValueError("Melo seed must be between 0 and 4294967295")
    model_sha256 = _sha256_file(checkpoint_path)
    config_sha256 = _sha256_file(config_path)
    request_hash = _request_hash({"provider": "melo", "text_sha256": _sha256_file(source), "model_sha256": model_sha256, "config_sha256": config_sha256, "language": language, "speaker": speaker, "speed": speed, "seed": seed})
    cached = _cached_metadata(output, request_hash)
    if cached:
        return cached
    output.parent.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    existing_pythonpath = env.get("PYTHONPATH", "")
    env.update({
        "PYTHONPATH": str(source_path) + (os.pathsep + existing_pythonpath if existing_pythonpath else ""),
        "HF_HOME": str(cache_path), "HF_HUB_CACHE": str(cache_path / "hub"),
        "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
    })
    script = (
        "from pathlib import Path; import sys, random, numpy as np, torch; "
        "seed=int(sys.argv[8]); random.seed(seed); np.random.seed(seed); torch.manual_seed(seed); "
        "from melo.api import TTS; "
        "text=Path(sys.argv[1]).read_text(encoding='utf-8'); "
        "model=TTS(language=sys.argv[4],device='cpu',config_path=sys.argv[5],ckpt_path=sys.argv[6]); "
        "speaker=model.hps.data.spk2id[sys.argv[7]]; "
        "model.tts_to_file(text,speaker,sys.argv[2],speed=float(sys.argv[3]),quiet=True)"
    )
    started = time.monotonic()
    result = subprocess.run([str(python_executable), "-c", script, str(source), str(output), str(speed), language, str(config_path), str(checkpoint_path), speaker, str(seed)],
                            cwd=str(root), env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900)
    if result.returncode or not output.is_file() or output.stat().st_size < 44:
        raise RuntimeError((result.stderr or result.stdout or "MeloTTS did not produce a WAV file")[-4000:])
    with wave.open(str(output), "rb") as wav:
        duration, sample_rate, channels = wav.getnframes() / wav.getframerate(), wav.getframerate(), wav.getnchannels()
    metadata = {
        "provider": "MeloTTS local", "language": language, "speaker": speaker,
        "model": checkpoint_path.name, "model_sha256": model_sha256,
        "config_sha256": config_sha256, "speed": speed, "seed": seed,
        "text_file": source.relative_to(root).as_posix(), "output": output.relative_to(root).as_posix(),
        "bytes": output.stat().st_size, "duration_seconds": round(duration, 3),
        "output_sha256": _sha256_file(output),
        "sample_rate_hz": sample_rate, "channels": channels,
        "duration_ms": round((time.monotonic() - started) * 1000),
        "known_additional_api_cost_usd": 0, "offline_only": True,
        "model_license_review_required": True, "voice_data_rights_review_required": True,
        "request_hash": request_hash, "cached": False,
    }
    output.with_suffix(".json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return metadata
