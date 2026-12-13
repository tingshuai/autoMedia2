from __future__ import annotations

import json
from pathlib import Path
from pydantic import BaseModel, ConfigDict, Field
from typing import Literal


class Claim(BaseModel):
    model_config = ConfigDict(extra="forbid")
    claim_id: str
    statement: str
    evidence_ids: list[str] = Field(min_length=1)
    use_in_narration: bool = False
    analysis_status: Literal["verified", "partial", "inference", "unverified"] | None = None


class ClaimArchive(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: int = 1
    claims: list[Claim] = Field(default_factory=list)


def validate_claim_archive(research_file: Path, claims_file: Path) -> list[str]:
    research = json.loads(research_file.read_text(encoding="utf-8"))
    archive = ClaimArchive.model_validate_json(claims_file.read_text(encoding="utf-8"))
    evidence = {item["id"]: item for item in research.get("evidence", [])}
    errors = []
    seen = set()
    for claim in archive.claims:
        if claim.claim_id in seen:
            errors.append(f"duplicate claim id: {claim.claim_id}")
        seen.add(claim.claim_id)
        for evidence_id in claim.evidence_ids:
            item = evidence.get(evidence_id)
            if item is None:
                errors.append(f"{claim.claim_id}: missing evidence {evidence_id}")
            elif claim.use_in_narration and (item.get("verification") != "verified" or item.get("source_type") in {"inference", "unverified", "user_feedback"}):
                errors.append(f"{claim.claim_id}: evidence {evidence_id} is not verified for factual narration")
    return errors
