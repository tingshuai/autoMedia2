from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from pathlib import Path
from pydantic import ValidationError

from .models import ProductionPlan


def create_plan(project_dir: Path, endpoint: str | None, model: str, api_key: str | None = None, overwrite: bool = False, provider: str = "openai-compatible") -> Path:
    root = project_dir.resolve()
    analysis_path = root / "research" / "analysis.json"
    angles_path = root / "positioning" / "angles.json"
    research_path = root / "research" / "repository.json"
    if not all(p.is_file() for p in (analysis_path, angles_path, research_path)):
        raise ValueError("Run research and analysis first; an evidence-backed selected angle is required")
    output = root / "storyboard" / "plan.json"
    if output.exists() and not overwrite:
        raise ValueError("A storyboard already exists; review it or pass --overwrite to replace it")
    research = json.loads(research_path.read_text(encoding="utf-8"))
    angles = json.loads(angles_path.read_text(encoding="utf-8"))
    selected = [angle for angle in angles.get("angles", []) if angle.get("selected")]
    if len(selected) != 1:
        raise ValueError("Positioning must contain exactly one selected angle")
    verified = {e["id"] for e in research.get("evidence", []) if e.get("verification") == "verified"}
    payload = {"analysis": json.loads(analysis_path.read_text(encoding="utf-8")), "selected_angle": selected[0],
               "verified_evidence": [e for e in research.get("evidence", []) if e.get("id") in verified],
               "repository": research.get("full_name"), "version": research.get("latest_release")}
    system = "Act as a short-video director. Create a JSON ProductionPlan for a 30-90 second vertical software demo. Write narration, captions, platform copy and the software page in natural Simplified Chinese. Select the supplied winning angle. Create 5-10 concrete shots. Each shot must include shot_id,purpose,feature,user_pain,evidence_ids,visual_description,capture_method,duration_seconds,key_actions,focus_region,composition,narration,acceptance,fallback. capture_method must be screen_recording, screenshot, graphic, authorized_media, human_recording, handheld, or multi_device. Every factual shot and narration must cite only the supplied verified evidence IDs. Do not invent UI or software behavior; use real screen capture for software features. Include platform-specific publishing_copy and concise distribution_page data. Return only JSON matching ProductionPlan fields: schema_version=1,software_name,target_platforms,target_duration_seconds 30..90,selected_angle,storyboard,narration,publishing_copy,distribution_page,requires_human_review=true."
    request_body = json.dumps({"model": model, "temperature": 0.2, "response_format": {"type": "json_object"}, "messages": [{"role": "system", "content": system}, {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]}).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if api_key: headers["Authorization"] = f"Bearer {api_key}"
    if provider == "codex":
        from .codex_provider import run_codex_json
        strings = lambda: {"type": "array", "items": {"type": "string"}}
        scores = {key: {"type": "integer"} for key in ["demand_strength", "pain_prevalence", "novelty", "visual_appeal", "comprehension_ease", "save_value", "share_value", "download_potential", "asset_difficulty"]}
        angle = {"type": "object", "properties": {"title": {"type": "string"}, "user_pain": {"type": "string"}, "user_value": {"type": "string"}, "hook": {"type": "string"}, "scores": {"type": "object", "properties": scores, "required": list(scores), "additionalProperties": False}, "evidence_ids": strings(), "selected": {"type": "boolean"}}, "required": ["title", "user_pain", "user_value", "hook", "scores", "evidence_ids", "selected"], "additionalProperties": False}
        shot_fields = {"shot_id": {"type": "string"}, "purpose": {"type": "string"}, "feature": {"type": "string"}, "user_pain": {"type": "string"}, "evidence_ids": strings(), "visual_description": {"type": "string"}, "capture_method": {"type": "string"}, "duration_seconds": {"type": "number"}, "key_actions": strings(), "focus_region": {"type": ["string", "null"]}, "composition": {"type": ["string", "null"]}, "narration": {"type": "string"}, "acceptance": strings(), "fallback": {"type": "string"}}
        fields = {"schema_version": {"type": "integer"}, "software_name": {"type": "string"}, "target_platforms": strings(), "target_duration_seconds": {"type": "integer"}, "selected_angle": angle, "storyboard": {"type": "array", "items": {"type": "object", "properties": shot_fields, "required": list(shot_fields), "additionalProperties": False}}, "narration": {"type": "string"}, "publishing_copy": {"type": "object", "properties": {}, "additionalProperties": {"type": "string"}}, "distribution_page": {"type": "object", "properties": {}, "additionalProperties": {"type": "string"}}, "requires_human_review": {"type": "boolean"}}
        schema = {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}
        data, _ = run_codex_json(root, "storyboard-planning", system + "\n\nResearch and selected angle:\n" + json.dumps(payload, ensure_ascii=False), schema, model or None)
        try:
            plan = ProductionPlan.model_validate(data)
        except ValidationError as exc:
            raise ValueError(f"Codex storyboard did not match schema: {exc}") from exc
    elif provider == "openai-compatible":
        if not endpoint:
            raise ValueError("OpenAI-compatible provider requires --endpoint")
        request = urllib.request.Request(endpoint.rstrip("/") + "/chat/completions", data=request_body, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                result = json.loads(response.read())
            plan = ProductionPlan.model_validate_json(result["choices"][0]["message"]["content"])
        except (urllib.error.URLError, TimeoutError) as exc:
            raise RuntimeError(f"Storyboard model request failed: {exc}") from exc
        except (KeyError, IndexError, ValidationError, TypeError) as exc:
            raise ValueError(f"Model storyboard did not match schema: {exc}") from exc
    else:
        raise ValueError("Provider must be codex or openai-compatible")
    duration = sum(shot.duration_seconds for shot in plan.storyboard)
    if not 30 <= duration <= 90 or not 5 <= len(plan.storyboard) <= 10:
        raise ValueError("Storyboard must contain 5-10 shots and total 30-90 seconds")
    if abs(plan.target_duration_seconds - duration) > 5:
        raise ValueError("Declared target duration must be within five seconds of combined shot durations")
    if not plan.selected_angle.selected or set(plan.selected_angle.evidence_ids) != set(selected[0].get("evidence_ids", [])):
        raise ValueError("Model must retain the selected, evidence-backed positioning angle")
    for shot in plan.storyboard:
        if not shot.evidence_ids or set(shot.evidence_ids) - verified:
            raise ValueError(f"Shot {shot.shot_id} cites missing or unverified evidence")
        # Models occasionally place citations inline despite the structured evidence field.
        shot.narration = re.sub(r"\s*\[[A-Za-z0-9_-]+\]\s*", " ", shot.narration).strip()
    plan.narration = re.sub(r"\s*\[[A-Za-z0-9_-]+\]\s*", " ", plan.narration).strip()
    plan.publishing_copy = {key: re.sub(r"\s*\[[A-Za-z0-9_-]+\]\s*", " ", value).strip() for key, value in plan.publishing_copy.items()}
    plan.distribution_page = {key: re.sub(r"\s*\[[A-Za-z0-9_-]+\]\s*", " ", value).strip() for key, value in plan.distribution_page.items()}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(plan.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return output
