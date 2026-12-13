from __future__ import annotations

import json
import hashlib
import re
from pathlib import Path

from .models import ProductionPlan


def build_delivery_package(project_dir: Path, plan_path: Path, video: str, cover: str, captions: str, qa_report: str, speech_qa: str | None = None, subtitle_qa: str | None = None) -> Path:
    root = project_dir.resolve()

    def project_file(value: str, label: str) -> Path:
        path = (root / value).resolve()
        if root not in path.parents or not path.is_file():
            raise ValueError(f"{label} must reference an existing file inside the project")
        return path

    plan_path = plan_path.resolve()
    if root not in plan_path.parents:
        raise ValueError("Production plan must be inside the project")
    plan = ProductionPlan.model_validate_json(plan_path.read_text(encoding="utf-8"))
    repo = json.loads((root / "research" / "repository.json").read_text(encoding="utf-8"))
    report_path = project_file(qa_report, "QA report")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    if report.get("errors"):
        raise ValueError("Technical QA has unresolved errors")
    speech_report_path = None
    if speech_qa:
        speech_report_path = project_file(speech_qa, "Speech QA report")
        if not subtitle_qa:
            raise ValueError("Subtitle QA is required when packaging a speech-audited video")
    subtitle_report_path = None
    if subtitle_qa:
        subtitle_report_path = project_file(subtitle_qa, "Subtitle QA report")
        subtitle_report = json.loads(subtitle_report_path.read_text(encoding="utf-8"))
        if subtitle_report.get("captions_sha256") != hashlib.sha256(project_file(captions, "Captions").read_bytes()).hexdigest():
            raise ValueError("Subtitle QA report does not match the delivered captions file")
        if speech_report_path and subtitle_report.get("speech_report_sha256") != hashlib.sha256(speech_report_path.read_bytes()).hexdigest():
            raise ValueError("Subtitle QA report does not match the supplied speech QA report")
        if subtitle_report.get("errors") or subtitle_report.get("decision") != "passed_automated_checks":
            raise ValueError("Subtitle QA has unresolved automated errors")
    media = {}
    for name, value in (("video", video), ("cover", cover), ("captions", captions)):
        path = project_file(value, name)
        media[name] = path.relative_to(root).as_posix()
    evidence = {item["id"]: item for item in repo.get("evidence", [])}
    used_ids = sorted({eid for shot in plan.storyboard for eid in shot.evidence_ids})
    unknown = [eid for eid in used_ids if eid not in evidence]
    if unknown:
        raise ValueError("Storyboard cites unknown evidence: " + ", ".join(unknown))
    unverified = [eid for eid in used_ids if evidence[eid].get("verification") != "verified"]
    if unverified:
        raise ValueError("Delivery claims cite evidence that is not verified: " + ", ".join(unverified))
    official_download = next((url for url in repo.get("official_links", []) if url), repo["repository_url"])
    page = {"name": plan.software_name, "summary": plan.distribution_page, "repository": repo["repository_url"],
            "official_download_or_source": official_download, "license_spdx": repo.get("license_spdx"),
            "latest_release": repo.get("latest_release"), "evidence": [evidence[eid] for eid in used_ids],
            "claims_require_manual_review": True}
    public_copy = {key: re.sub(r"\s*\[[A-Za-z0-9_-]+\]\s*", " ", value).strip() for key, value in plan.publishing_copy.items()}
    page["summary"] = {key: re.sub(r"\s*\[[A-Za-z0-9_-]+\]\s*", " ", value).strip() if isinstance(value, str) else value for key, value in page["summary"].items()}
    package = {**media, "platform_copy": public_copy, "software_page": page,
               "technical_qa": qa_report, "manual_release_approval": "pending"}
    if speech_report_path:
        package["speech_qa"] = speech_report_path.relative_to(root).as_posix()
    if subtitle_report_path:
        package["subtitle_qa"] = subtitle_report_path.relative_to(root).as_posix()
    output = root / "delivery" / "package.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(package, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return output
