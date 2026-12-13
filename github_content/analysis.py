from __future__ import annotations

import json
import hashlib
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from .store import Store, utcnow


class Finding(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str
    evidence_ids: list[str] = Field(min_length=1)
    status: str


class StoryAngle(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str
    user_pain: str
    user_value: str
    hook: str
    evidence_ids: list[str] = Field(min_length=1)
    status: str
    scores: dict[str, int]


class ResearchAnalysis(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: int = 1
    software_summary: Finding
    target_users: list[Finding]
    pains_and_alternatives: list[Finding]
    core_features: list[Finding]
    constraints_and_faq: list[Finding]
    security_and_license_questions: list[Finding]
    install_steps: list[Finding]
    story_angles: list[StoryAngle]
    open_questions: list[str]


def analyze(project_dir: Path, endpoint: str | None, model: str, api_key: str | None = None, provider: str = "openai-compatible") -> Path:
    research_path = project_dir / "research" / "repository.json"
    raw = json.loads(research_path.read_text(encoding="utf-8"))
    evidence = {item["id"]: item for item in raw.get("evidence", [])}
    if not evidence:
        raise ValueError("Research evidence is empty")
    compact = {k: raw.get(k) for k in ("full_name", "description", "license_spdx", "latest_release", "topics", "official_links", "releases", "issues", "discussions", "limitations")}
    compact["readme_excerpt"] = (raw.get("readme_excerpt") or "")[:18_000]
    compact["source_samples"] = [{"path": s.get("path"), "url": s.get("url"), "content_excerpt": (s.get("content_excerpt") or "")[:6_000]} for s in raw.get("source_samples", [])[:6]]
    compact["evidence"] = [{"id": e["id"], "claim": e.get("claim"), "source_type": e.get("source_type"), "source_url": e.get("source_url"), "verification": e.get("verification")} for e in evidence.values()]
    request_hash = hashlib.sha256(json.dumps({"endpoint": endpoint, "provider": provider, "model": model, "input": compact}, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    out = project_dir / "research" / "analysis.json"
    cache_path = project_dir / "research" / "analysis.meta.json"
    if out.is_file() and cache_path.is_file():
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        if cached.get("request_hash") == request_hash:
            return out
    system = "Analyze software from the supplied evidence. Do not infer features as facts. Every Finding must cite existing evidence IDs and set status to one of verified, partial, inference, or unverified. Never promote evidence verification status. Identify user pains, conventional alternatives, constraints, security/license questions, and at least three varied visual story angles with factual claim evidence. Score each angle on demand_strength, pain_prevalence, novelty, visual_appeal, comprehension_ease, save_value, share_value, download_potential, asset_difficulty using integers 1..5; asset_difficulty is scored higher when easier to obtain. Return only JSON matching: {schema_version:1,software_summary:Finding,target_users:Finding[],pains_and_alternatives:Finding[],core_features:Finding[],constraints_and_faq:Finding[],security_and_license_questions:Finding[],install_steps:Finding[],story_angles:StoryAngle[],open_questions:string[]}. Finding is {text:string,evidence_ids:string[],status:string}; StoryAngle is {title:string,user_pain:string,user_value:string,hook:string,evidence_ids:string[],status:string,scores:object}."
    body = json.dumps({"model": model, "temperature": 0, "response_format": {"type": "json_object"}, "messages": [{"role": "system", "content": system}, {"role": "user", "content": json.dumps(compact, ensure_ascii=False)}]}).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if api_key: headers["Authorization"] = f"Bearer {api_key}"
    started = time.perf_counter()
    started_at = utcnow()
    if provider == "codex":
        from .codex_provider import run_codex_json
        finding = {"type": "object", "properties": {"text": {"type": "string"}, "evidence_ids": {"type": "array", "items": {"type": "string"}}, "status": {"type": "string"}}, "required": ["text", "evidence_ids", "status"], "additionalProperties": False}
        dims = ["demand_strength", "pain_prevalence", "novelty", "visual_appeal", "comprehension_ease", "save_value", "share_value", "download_potential", "asset_difficulty"]
        angle = {"type": "object", "properties": {"title": {"type": "string"}, "user_pain": {"type": "string"}, "user_value": {"type": "string"}, "hook": {"type": "string"}, "evidence_ids": {"type": "array", "items": {"type": "string"}}, "status": {"type": "string"}, "scores": {"type": "object", "properties": {key: {"type": "integer"} for key in dims}, "required": dims, "additionalProperties": False}}, "required": ["title", "user_pain", "user_value", "hook", "evidence_ids", "status", "scores"], "additionalProperties": False}
        fields = {"schema_version": {"type": "integer"}, "software_summary": finding, **{key: {"type": "array", "items": finding} for key in ["target_users", "pains_and_alternatives", "core_features", "constraints_and_faq", "security_and_license_questions", "install_steps"]}, "story_angles": {"type": "array", "items": angle}, "open_questions": {"type": "array", "items": {"type": "string"}}}
        schema = {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}
        text = system + "\n\nEvidence bundle:\n" + json.dumps(compact, ensure_ascii=False)
        data, _ = run_codex_json(project_dir, "software-analysis", text, schema, model or None)
        result = {"choices": [{"message": {"content": json.dumps(data, ensure_ascii=False)}}], "usage": {}}
    elif provider == "openai-compatible":
        if not endpoint:
            raise ValueError("OpenAI-compatible provider requires --endpoint")
        request = urllib.request.Request(endpoint.rstrip("/") + "/chat/completions", data=body, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                result = json.loads(response.read())
        except (urllib.error.URLError, TimeoutError) as exc:
            raise RuntimeError(f"Model request failed: {exc}") from exc
    else:
        raise ValueError("Provider must be codex or openai-compatible")
    try:
        content = result["choices"][0]["message"]["content"]
        analysis = ResearchAnalysis.model_validate_json(content)
    except (KeyError, IndexError, ValidationError, TypeError) as exc:
        raise ValueError(f"Model response did not match research schema: {exc}") from exc
    findings = [analysis.software_summary, *analysis.target_users, *analysis.pains_and_alternatives, *analysis.core_features, *analysis.constraints_and_faq, *analysis.security_and_license_questions, *analysis.install_steps]
    for finding in findings:
        missing = set(finding.evidence_ids) - set(evidence)
        if missing:
            raise ValueError(f"Model cited unknown evidence IDs: {', '.join(sorted(missing))}")
        if finding.status == "verified" and any(evidence[eid].get("verification") != "verified" for eid in finding.evidence_ids):
            raise ValueError("Model cannot promote unverified evidence to verified")
    dimensions = {"demand_strength", "pain_prevalence", "novelty", "visual_appeal", "comprehension_ease", "save_value", "share_value", "download_potential", "asset_difficulty"}
    for angle in analysis.story_angles:
        ids = angle.evidence_ids
        if set(ids) - set(evidence):
            raise ValueError("Every story angle must cite existing evidence IDs")
        if not dimensions.issubset(angle.scores) or any(not 1 <= angle.scores[key] <= 5 for key in dimensions):
            raise ValueError("Story angles must score all nine dimensions from 1 to 5")
        if angle.status == "verified" and any(evidence[eid].get("verification") != "verified" for eid in ids):
            raise ValueError("A story angle cannot promote unverified evidence to verified")
    out.write_text(json.dumps(analysis.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    usage = result.get("usage", {})
    duration_ms = round((time.perf_counter() - started) * 1000)
    cache_path.write_text(json.dumps({"provider": provider, "model": model, "request_hash": request_hash, "duration_ms": duration_ms, "input_tokens": usage.get("prompt_tokens"), "output_tokens": usage.get("completion_tokens"), "cached": False}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if provider != "codex":
        store = Store(project_dir)
        store.db.execute("INSERT INTO model_runs(provider,purpose,model,request_hash,started_at,duration_ms,input_tokens,output_tokens,actual_cost_usd,status) VALUES(?,?,?,?,?,?,?,?,?,?)", (provider, "software-analysis", model, request_hash, started_at, duration_ms, usage.get("prompt_tokens"), usage.get("completion_tokens"), None, "completed"))
        store.event("model_run.completed", {"purpose": "software-analysis", "provider": provider, "model": model, "request_hash": request_hash})
        store.db.commit()
        store.close()
    claims_path = project_dir / "knowledge" / "claims.json"
    claims_path.parent.mkdir(parents=True, exist_ok=True)
    claims_doc = json.loads(claims_path.read_text(encoding="utf-8")) if claims_path.exists() else {"schema_version": 1, "claims": []}
    existing = {claim.get("claim_id") for claim in claims_doc.setdefault("claims", [])}
    sections = [analysis.software_summary, *analysis.target_users, *analysis.pains_and_alternatives, *analysis.core_features, *analysis.constraints_and_faq, *analysis.security_and_license_questions, *analysis.install_steps]
    for index, finding in enumerate(sections):
        claim_id = f"analysis-{index + 1:03}"
        if claim_id in existing:
            continue
        claims_doc["claims"].append({"claim_id": claim_id, "statement": finding.text, "evidence_ids": finding.evidence_ids,
                                     "use_in_narration": finding.status == "verified" and all(evidence[eid].get("verification") == "verified" for eid in finding.evidence_ids),
                                     "analysis_status": finding.status})
    claims_path.write_text(json.dumps(claims_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if analysis.story_angles:
        angles = [angle.model_dump() for angle in analysis.story_angles]
        score = lambda angle: sum(value for key, value in angle["scores"].items() if key != "asset_difficulty") + angle["scores"]["asset_difficulty"]
        chosen = max(range(len(angles)), key=lambda i: (score(angles[i]), -i))
        for i, angle in enumerate(angles): angle["selected"] = i == chosen
        positioning_path = project_dir / "positioning" / "angles.json"
        positioning_path.parent.mkdir(parents=True, exist_ok=True)
        positioning_path.write_text(json.dumps({"angles": angles}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return out
