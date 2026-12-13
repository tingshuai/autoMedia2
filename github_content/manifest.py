from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .models import ProductionPlan, RenderManifest, RenderShot


class ShotAsset(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: str
    source_start: float = Field(ge=0)
    duration_seconds: float | None = Field(default=None, gt=0)
    focus: list[float] = Field(default_factory=lambda: [0.5, 0.5], min_length=2, max_length=2)
    caption: str = Field(min_length=1)
    asset_rights: Literal["original", "authorized", "public_domain"]
    rights_source: str = Field(min_length=1)


class AssetMap(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal[1] = 1
    output: str = "renders/final.mp4"
    voiceover: str | None = None
    music: str | None = None
    music_rights: Literal["original", "authorized", "none"] = "none"
    cover_second: float = Field(default=1, ge=0)
    brand: str = "ohoo.fyi"
    shots: dict[str, ShotAsset]


def _digest(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(block)
    return hasher.hexdigest()


def _inside(root: Path, value: str, label: str, must_exist: bool = True) -> Path:
    path = (root / value).resolve()
    if path == root or root not in path.parents:
        raise ValueError(f"{label} must stay inside the project: {value}")
    if must_exist and not path.is_file():
        raise ValueError(f"{label} does not exist: {value}")
    return path


def build_render_manifest(project_dir: Path, plan_file: str, asset_map_file: str,
                          output_file: str, overwrite: bool = False) -> Path:
    """Deterministically combine a storyboard with human-mapped, rights-cleared footage."""
    root = project_dir.resolve()
    plan_path = _inside(root, plan_file, "Storyboard plan")
    asset_map_path = _inside(root, asset_map_file, "Asset map")
    output_path = _inside(root, output_file, "Render manifest output", must_exist=False)
    if output_path.suffix.lower() != ".json":
        raise ValueError("Render manifest output must use the .json extension")
    if output_path in {plan_path, asset_map_path, (root / "research" / "repository.json").resolve()}:
        raise ValueError("Render manifest output cannot replace its storyboard, asset map, or research evidence")
    if output_path.exists() and not overwrite:
        raise ValueError(f"Render manifest already exists; use --overwrite to replace it: {output_file}")
    plan = ProductionPlan.model_validate_json(plan_path.read_text(encoding="utf-8"))
    mapping = AssetMap.model_validate_json(asset_map_path.read_text(encoding="utf-8"))
    shot_ids = {shot.shot_id for shot in plan.storyboard}
    mapped_ids = set(mapping.shots)
    if shot_ids != mapped_ids:
        raise ValueError(f"Asset map shot IDs must exactly match the storyboard (missing={sorted(shot_ids - mapped_ids)}, extra={sorted(mapped_ids - shot_ids)})")
    evidence_path = _inside(root, "research/repository.json", "Research evidence")
    protected_inputs = {plan_path, asset_map_path, evidence_path}
    protected_inputs.update(_inside(root, item.source, "Mapped source footage") for item in mapping.shots.values())
    if mapping.voiceover:
        protected_inputs.add(_inside(root, mapping.voiceover, "Voiceover"))
    if mapping.music:
        protected_inputs.add(_inside(root, mapping.music, "Music"))
    if output_path in protected_inputs:
        raise ValueError("Render manifest output cannot replace project inputs")
    research = json.loads(evidence_path.read_text(encoding="utf-8"))
    evidence = {item["id"]: item for item in research.get("evidence", [])}
    render_shots = []
    for shot in plan.storyboard:
        unknown = set(shot.evidence_ids) - set(evidence)
        unverified = [eid for eid in shot.evidence_ids if eid in evidence and evidence[eid].get("verification") != "verified"]
        if unknown or unverified or not shot.evidence_ids:
            raise ValueError(f"{shot.shot_id}: all claims require existing verified evidence (unknown={sorted(unknown)}, unverified={sorted(unverified)})")
        asset = mapping.shots[shot.shot_id]
        source_path = _inside(root, asset.source, f"{shot.shot_id} source footage")
        if any(not 0 <= value <= 1 for value in asset.focus):
            raise ValueError(f"{shot.shot_id}: focus coordinates must be between 0 and 1")
        render_shots.append(RenderShot(
            shot_id=shot.shot_id, source=asset.source, source_start=asset.source_start,
            duration_seconds=asset.duration_seconds or shot.duration_seconds,
            focus=asset.focus, caption=asset.caption, narration=shot.narration,
            evidence_ids=shot.evidence_ids, source_sha256=_digest(source_path),
            asset_rights=asset.asset_rights, rights_source=asset.rights_source,
        ))
    total = sum(shot.duration_seconds for shot in render_shots)
    if not 30 <= total <= 90:
        raise ValueError(f"Mapped render duration must be 30..90 seconds (got {total:.2f})")
    video_output = _inside(root, mapping.output, "Rendered video output", must_exist=False)
    if video_output.suffix.lower() != ".mp4":
        raise ValueError("Rendered video output must use the .mp4 extension")
    protected_paths = {plan_path, asset_map_path, evidence_path, output_path}
    protected_paths.update((root / shot.source).resolve() for shot in render_shots)
    if mapping.voiceover:
        voiceover_path = _inside(root, mapping.voiceover, "Voiceover")
        protected_paths.add(voiceover_path)
        if output_path == voiceover_path:
            raise ValueError("Render manifest output cannot replace the voiceover")
    if mapping.music:
        music_path = _inside(root, mapping.music, "Music")
        protected_paths.add(music_path)
        if output_path == music_path:
            raise ValueError("Render manifest output cannot replace the music asset")
    if video_output in protected_paths:
        raise ValueError("Rendered video output cannot overwrite a project source or manifest")
    if mapping.cover_second >= total:
        raise ValueError("Cover timestamp must be inside the finished video")
    if mapping.music:
        if mapping.music_rights not in {"original", "authorized"}:
            raise ValueError("Music requires an original or authorized rights declaration")
    manifest = RenderManifest(
        schema_version=1, output=mapping.output, shots=render_shots,
        voiceover=mapping.voiceover, music=mapping.music,
        music_rights=mapping.music_rights, cover_second=mapping.cover_second,
        brand=mapping.brand, source_plan=plan_path.relative_to(root).as_posix(),
        source_plan_sha256=_digest(plan_path), asset_map=asset_map_path.relative_to(root).as_posix(),
        asset_map_sha256=_digest(asset_map_path),
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = output_path.with_name(f".{output_path.name}.{uuid.uuid4().hex}.tmp")
    temp_path.write_text(manifest.model_dump_json(indent=2) + "\n", encoding="utf-8")
    temp_path.replace(output_path)
    return output_path
