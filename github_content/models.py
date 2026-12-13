from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, HttpUrl


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", use_enum_values=True)


class Evidence(StrictModel):
    id: str
    claim: str
    source_type: Literal["tested", "official", "source", "user_feedback", "inference", "unverified"]
    source_url: str
    version: str | None = None
    acquired_at: datetime = Field(default_factory=now_utc)
    verification: Literal["verified", "partial", "not_verified"] = "not_verified"
    notes: str = ""


class RepositoryResearch(StrictModel):
    schema_version: Literal[1] = 1
    repository_url: HttpUrl
    full_name: str
    description: str | None = None
    default_branch: str
    latest_release: str | None = None
    license_spdx: str | None = None
    archived: bool = False
    topics: list[str] = Field(default_factory=list)
    readme_path: str | None = None
    readme_excerpt: str = ""
    tree_paths: list[str] = Field(default_factory=list)
    source_files: list[str] = Field(default_factory=list)
    source_samples: list[dict] = Field(default_factory=list)
    releases: list[dict] = Field(default_factory=list)
    issues: list[dict] = Field(default_factory=list)
    discussions: list[dict] = Field(default_factory=list)
    official_links: list[str] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)
    collected_at: datetime = Field(default_factory=now_utc)
    limitations: list[str] = Field(default_factory=list)


class StoryAngle(StrictModel):
    title: str
    user_pain: str
    user_value: str
    hook: str
    scores: dict[str, int] = Field(default_factory=dict)
    evidence_ids: list[str] = Field(default_factory=list)
    selected: bool = False


class Shot(StrictModel):
    shot_id: str
    purpose: str
    feature: str
    user_pain: str
    evidence_ids: list[str]
    visual_description: str
    capture_method: Literal["screen_recording", "screenshot", "graphic", "authorized_media", "human_recording", "handheld", "multi_device"]
    duration_seconds: float = Field(gt=0)
    key_actions: list[str] = Field(default_factory=list)
    focus_region: str | None = None
    composition: str | None = None
    narration: str = ""
    acceptance: list[str] = Field(default_factory=list)
    fallback: str = ""


class ProductionPlan(StrictModel):
    schema_version: Literal[1] = 1
    software_name: str
    target_platforms: list[str] = Field(default_factory=list)
    target_duration_seconds: int = Field(default=45, ge=30, le=90)
    selected_angle: StoryAngle | None = None
    storyboard: list[Shot] = Field(default_factory=list)
    narration: str = ""
    publishing_copy: dict[str, str] = Field(default_factory=dict)
    distribution_page: dict[str, str] = Field(default_factory=dict)
    requires_human_review: bool = True


class HumanTask(StrictModel):
    task_id: str
    title: str
    reason: str
    what_to_capture: str
    operating_steps: list[str]
    composition: str
    phone_screen_recording: bool = False
    acceptance: list[str] = Field(default_factory=list)
    status: Literal["open", "in_progress", "done", "blocked"] = "open"
    created_at: datetime = Field(default_factory=now_utc)


class RenderShot(StrictModel):
    shot_id: str
    source: str
    source_start: float = Field(ge=0)
    duration_seconds: float = Field(gt=0)
    focus: list[float] = Field(default_factory=lambda: [0.5, 0.5], min_length=2, max_length=2)
    caption: str = ""
    narration: str = ""
    evidence_ids: list[str] = Field(min_length=1)
    source_sha256: str | None = None
    asset_rights: Literal["original", "authorized", "public_domain", "unknown"] = "unknown"
    rights_source: str = ""


class RenderManifest(StrictModel):
    schema_version: Literal[1] = 1
    output: str
    shots: list[RenderShot] = Field(min_length=1)
    voiceover: str | None = None
    music: str | None = None
    music_rights: Literal["original", "authorized", "none"] = "none"
    cover_second: float = Field(default=1, ge=0)
    brand: str = ""
    source_plan: str | None = None
    source_plan_sha256: str | None = None
    asset_map: str | None = None
    asset_map_sha256: str | None = None

