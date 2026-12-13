from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import time
from pathlib import Path

from .store import Store, utcnow


def run_codex_json(project_dir: Path, purpose: str, prompt: str, schema: dict, model: str | None = None) -> tuple[dict, dict]:
    root = project_dir.resolve()
    key = hashlib.sha256(json.dumps({"purpose": purpose, "prompt": prompt, "schema": schema, "model": model}, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    run_dir = root / ".workflow" / "codex-runs" / key
    result_path = run_dir / "result.json"
    if result_path.is_file():
        return json.loads(result_path.read_text(encoding="utf-8")), {"cached": True, "request_hash": key, "provider": "codex-cli", "model": model or "configured-default"}
    executable = shutil.which("codex.exe") or shutil.which("codex")
    if not executable:
        raise RuntimeError("Codex CLI was not found. Install or configure CODEX_CLI; no paid API fallback is attempted.")
    run_dir.mkdir(parents=True, exist_ok=True)
    schema_path = run_dir / "output-schema.json"
    output_path = run_dir / "result.json"
    events_path = run_dir / "events.jsonl"
    schema_path.write_text(json.dumps(schema, ensure_ascii=False, indent=2), encoding="utf-8")
    command = [executable, "exec", "--json", "--sandbox", "read-only", "-C", str(root), "--output-schema", str(schema_path), "-o", str(output_path)]
    if model: command += ["--model", model]
    command += ["-"]
    started_at = utcnow(); started = time.perf_counter()
    try:
        proc = subprocess.run(command, input=prompt, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
        events_path.write_text(proc.stdout, encoding="utf-8")
        if proc.returncode or not output_path.is_file():
            error = (proc.stderr or proc.stdout or "Codex returned no final JSON output")[-6000:]
            Store(root).close()
            raise RuntimeError(f"Codex CLI failed without fallback: {error}")
        data = json.loads(output_path.read_text(encoding="utf-8"))
    except subprocess.TimeoutExpired as exc:
        events_path.write_text(str(exc.stdout or ""), encoding="utf-8", errors="replace")
        raise RuntimeError("Codex CLI timed out; run state and event log were retained. Do not auto-retry to avoid duplicate usage.") from exc
    duration_ms = round((time.perf_counter() - started) * 1000)
    input_tokens = output_tokens = None
    for line in proc.stdout.splitlines():
        try:
            event = json.loads(line)
            usage = event.get("usage") or event.get("token_usage") or {}
            input_tokens = usage.get("input_tokens", usage.get("prompt_tokens", input_tokens))
            output_tokens = usage.get("output_tokens", usage.get("completion_tokens", output_tokens))
        except (ValueError, AttributeError):
            continue
    store = Store(root)
    store.db.execute("INSERT INTO model_runs(provider,purpose,model,request_hash,started_at,duration_ms,input_tokens,output_tokens,actual_cost_usd,status) VALUES(?,?,?,?,?,?,?,?,?,?)", ("codex-cli", purpose, model or "configured-default", key, started_at, duration_ms, input_tokens, output_tokens, 0.0, "completed"))
    store.event("model_run.completed", {"purpose": purpose, "provider": "codex-cli", "request_hash": key, "duration_ms": duration_ms})
    store.db.commit(); store.close()
    return data, {"cached": False, "request_hash": key, "provider": "codex-cli", "model": model or "configured-default", "duration_ms": duration_ms, "input_tokens": input_tokens, "output_tokens": output_tokens, "actual_cost_usd": 0.0}
