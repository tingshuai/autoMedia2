from __future__ import annotations

import json
import hashlib
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

STAGES = ["research", "knowledge", "safety", "validation", "positioning", "storyboard", "capture", "edit", "independent_qa", "delivery"]


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


class Store:
    def __init__(self, project_dir: Path):
        self.project_dir = project_dir
        self.db_path = project_dir / ".workflow" / "state.sqlite3"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.db_path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS project (id TEXT PRIMARY KEY, repo_url TEXT NOT NULL, name TEXT NOT NULL, created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS stages (name TEXT PRIMARY KEY, status TEXT NOT NULL DEFAULT 'pending', updated_at TEXT NOT NULL, note TEXT NOT NULL DEFAULT '');
        CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, event TEXT NOT NULL, detail TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS artifacts (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, path TEXT NOT NULL, sha256 TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(kind,path,sha256));
        CREATE TABLE IF NOT EXISTS human_tasks (id TEXT PRIMARY KEY, title TEXT NOT NULL, reason TEXT NOT NULL, instructions TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open', created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS performance_feedback (id INTEGER PRIMARY KEY AUTOINCREMENT, platform TEXT NOT NULL, content_id TEXT NOT NULL, published_at TEXT, observed_at TEXT NOT NULL, views INTEGER, likes INTEGER, comments INTEGER, saves INTEGER, shares INTEGER, downloads INTEGER, watch_time_seconds REAL, source_note TEXT NOT NULL DEFAULT '');
        CREATE TABLE IF NOT EXISTS model_runs (id INTEGER PRIMARY KEY AUTOINCREMENT, provider TEXT NOT NULL, purpose TEXT NOT NULL, model TEXT NOT NULL, request_hash TEXT NOT NULL, started_at TEXT NOT NULL, duration_ms INTEGER NOT NULL, input_tokens INTEGER, output_tokens INTEGER, actual_cost_usd REAL, status TEXT NOT NULL, error TEXT NOT NULL DEFAULT '');
        """)
        self.db.commit()

    def initialize(self, project_id: str, repo_url: str, name: str) -> None:
        if self.db.execute("SELECT 1 FROM project").fetchone():
            raise ValueError("This project workspace is already initialized")
        self.db.execute("INSERT INTO project VALUES(?,?,?,?)", (project_id, repo_url, name, utcnow()))
        self.db.executemany("INSERT INTO stages(name,status,updated_at) VALUES(?,'pending',?)", [(s, utcnow()) for s in STAGES])
        self.event("project.created", {"id": project_id, "repository": repo_url})
        self.db.commit()

    def project(self):
        row = self.db.execute("SELECT * FROM project").fetchone()
        if row is None:
            raise ValueError("No initialized project in this directory")
        return dict(row)

    def stage_rows(self):
        return [dict(r) for r in self.db.execute("SELECT * FROM stages ORDER BY rowid")]

    def stage_status(self, name: str) -> str:
        row = self.db.execute("SELECT status FROM stages WHERE name=?", (name,)).fetchone()
        if row is None:
            raise ValueError(f"Unknown stage: {name}")
        return row["status"]

    def set_stage(self, name: str, status: str, note: str = "") -> None:
        if name not in STAGES or status not in {"pending", "in_progress", "blocked", "done"}:
            raise ValueError("Invalid stage or status")
        idx = STAGES.index(name)
        if status == "done":
            earlier = self.db.execute("SELECT name,status FROM stages ORDER BY rowid LIMIT ?", (idx,)).fetchall()
            unfinished = [r["name"] for r in earlier if r["status"] != "done"]
            if unfinished:
                raise ValueError(f"Cannot complete {name}; prerequisite stages incomplete: {', '.join(unfinished)}")
            self._check_stage_gate(name)
        elif self.stage_status(name) == "done":
            downstream = STAGES[STAGES.index(name) + 1:]
            if downstream:
                placeholders = ",".join("?" for _ in downstream)
                self.db.execute(f"UPDATE stages SET status='pending',updated_at=?,note='Invalidated after upstream stage changed' WHERE name IN ({placeholders})", (utcnow(), *downstream))
                self.event("stages.invalidated", {"upstream_stage": name, "stages": downstream})
        self.db.execute("UPDATE stages SET status=?,updated_at=?,note=? WHERE name=?", (status, utcnow(), note, name))
        if status == "done":
            folders = {"research": ["research"], "knowledge": ["knowledge"], "safety": ["safety"], "validation": ["validation"], "positioning": ["positioning"], "storyboard": ["storyboard"], "capture": ["capture"], "edit": ["renders", "scripts", "voice", "subtitles", "covers"], "independent_qa": ["qa"], "delivery": ["delivery"]}
            for folder in folders.get(name, []):
                root = self.project_dir / folder
                if root.exists():
                    for artifact in root.rglob("*"):
                        if artifact.is_file():
                            digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
                            self.db.execute("INSERT OR IGNORE INTO artifacts(kind,path,sha256,created_at) VALUES(?,?,?,?)", (name, artifact.relative_to(self.project_dir).as_posix(), digest, utcnow()))
            if name == "storyboard":
                self._create_manual_capture_tasks()
        self.event("stage.updated", {"stage": name, "status": status, "note": note})
        self.db.commit()

    def _create_manual_capture_tasks(self) -> None:
        from .models import ProductionPlan
        plan_path = self.project_dir / "storyboard" / "plan.json"
        plan = ProductionPlan.model_validate_json(plan_path.read_text(encoding="utf-8"))
        for shot in plan.storyboard:
            if shot.capture_method not in {"human_recording", "handheld", "multi_device"}:
                continue
            task_id = "capture-" + "".join(c.lower() if c.isalnum() or c in "-_" else "-" for c in shot.shot_id).strip("-")
            instructions = {"task_id": task_id, "title": f"Capture shot {shot.shot_id}", "reason": shot.purpose,
                "what_to_capture": shot.visual_description, "operating_steps": shot.key_actions or ["Follow the verified storyboard operation path"],
                "composition": shot.composition or shot.focus_region or "Frame actual software behavior and keep private data out of view",
                "phone_screen_recording": shot.capture_method in {"handheld", "multi_device"},
                "acceptance": shot.acceptance or ["Show genuine software behavior", "Hide personal data and credentials", "Provide the original recording"]}
            cur = self.db.execute("INSERT OR IGNORE INTO human_tasks(id,title,reason,instructions,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?)", (task_id, instructions["title"], shot.purpose, json.dumps(instructions, ensure_ascii=False), "open", utcnow(), utcnow()))
            if cur.rowcount:
                self.event("human_task.created_from_storyboard", {"task_id": task_id, "shot_id": shot.shot_id, "capture_method": shot.capture_method})

    def _check_stage_gate(self, name: str) -> None:
        if name == "research" and not (self.project_dir / "research" / "repository.json").is_file():
            raise ValueError("Research stage requires repository.json")
        if name == "knowledge":
            research = self.project_dir / "research" / "repository.json"
            claims = self.project_dir / "knowledge" / "claims.json"
            if not research.exists():
                raise ValueError("Knowledge archive requires research/repository.json")
            if not claims.exists():
                raise ValueError("Knowledge archive requires knowledge/claims.json")
            from .validation import validate_claim_archive
            errors = validate_claim_archive(research, claims)
            if errors:
                raise ValueError("Knowledge evidence check failed: " + "; ".join(errors))
            if not json.loads(claims.read_text(encoding="utf-8")).get("claims"):
                raise ValueError("Knowledge archive must contain analyzed software claims before completion")
        # Delivery is a prepared package for a human; publication and redistribution are never automated.
        safety_reviews = [p for p in (self.project_dir / "safety").glob("review*.json") if "template" not in p.name.lower()]
        validation_reports = [p for p in (self.project_dir / "validation").glob("report*.json") if "template" not in p.name.lower()]
        qa_reviews = [p for p in (self.project_dir / "qa").glob("review*.json") if "template" not in p.name.lower()]
        delivery_packages = [p for p in (self.project_dir / "delivery").glob("package*.json") if "template" not in p.name.lower()]
        if name == "safety" and not safety_reviews:
            raise ValueError("Safety gate requires a human-reviewed safety/review*.json artifact")
        if name == "safety":
            review = json.loads(safety_reviews[0].read_text(encoding="utf-8"))
            network_policy = review.get("network_policy")
            allowed_hosts = network_policy.get("allowed_hosts") if isinstance(network_policy, dict) else None
            if (review.get("decision") != "approved" or review.get("scope_authorized") is not True
                    or review.get("sensitive_access_blocked") is not True
                    or not review.get("sandbox_profile") or not isinstance(network_policy, dict)
                    or network_policy.get("egress") != "deny-by-default"
                    or network_policy.get("enforcement") not in {"vm-firewall", "vlan-firewall", "isolated-vswitch"}
                    or not isinstance(allowed_hosts, list)
                    or any(not isinstance(host, str) or not host.strip() or "*" in host for host in allowed_hosts)
                    or review.get("shared_folders") != [] or review.get("clipboard_sharing") is not False
                    or review.get("snapshot_restore") is not True or not review.get("resource_limits")
                    or review.get("commercial_redistribution") not in {"allowed", "official_link_only", "not_applicable"}):
                raise ValueError("Safety review must approve scope, isolation, blocked host resources, snapshot recovery, resource limits, and a known distribution route")
        if name == "validation" and not validation_reports:
            raise ValueError("Validation gate requires a functional validation report")
        if name == "validation":
            report = json.loads(validation_reports[0].read_text(encoding="utf-8"))
            if (report.get("decision") != "passed" or not report.get("results") or not report.get("tested_version")
                    or not report.get("environment") or not report.get("test_scope")):
                raise ValueError("Functional validation must include version, environment, scope, results, and decision=passed")
        if name == "independent_qa" and not qa_reviews:
            raise ValueError("Independent QA gate requires a separately authored qa/review*.json report")
        if name == "independent_qa":
            review = json.loads(qa_reviews[0].read_text(encoding="utf-8"))
            checks = ("evidence_checked", "privacy_checked", "visual_quality_checked", "claim_overstatement_checked")
            if review.get("decision") != "approved" or review.get("errors") or any(review.get(k) is not True for k in checks):
                raise ValueError("Independent QA must approve after evidence, privacy, visual, and claim checks, with no unresolved errors")
        if name == "positioning":
            path = self.project_dir / "positioning" / "angles.json"
            if not path.exists():
                raise ValueError("Positioning stage requires positioning/angles.json")
            angles = json.loads(path.read_text(encoding="utf-8"))
            if len(angles.get("angles", [])) < 2 or not any(a.get("selected") for a in angles.get("angles", [])):
                raise ValueError("Provide at least two scored angles and select one")
            dims = {"demand_strength", "pain_prevalence", "novelty", "visual_appeal", "comprehension_ease", "save_value", "share_value", "download_potential", "asset_difficulty"}
            for angle in angles["angles"]:
                scores = angle.get("scores", {})
                if not dims.issubset(scores) or any(not isinstance(scores[d], int) or not 1 <= scores[d] <= 5 for d in dims):
                    raise ValueError("Every positioning angle must score all nine dimensions from 1 to 5")
        if name == "storyboard":
            path = self.project_dir / "storyboard" / "plan.json"
            if not path.exists():
                raise ValueError("Storyboard stage requires storyboard/plan.json")
            from .models import ProductionPlan
            plan = ProductionPlan.model_validate_json(path.read_text(encoding="utf-8"))
            if not plan.storyboard or not plan.selected_angle:
                raise ValueError("Storyboard needs a selected angle and at least one shot")
            duration = sum(shot.duration_seconds for shot in plan.storyboard)
            if not 30 <= duration <= 90:
                raise ValueError("Storyboard total duration must be between 30 and 90 seconds")
            research = json.loads((self.project_dir / "research" / "repository.json").read_text(encoding="utf-8"))
            evidence_ids = {e["id"] for e in research.get("evidence", [])}
            for shot in plan.storyboard:
                if not shot.evidence_ids:
                    raise ValueError(f"{shot.shot_id} must cite at least one evidence item")
                missing = set(shot.evidence_ids) - evidence_ids
                if missing:
                    raise ValueError(f"{shot.shot_id} cites unknown evidence: {', '.join(sorted(missing))}")
                unverified = [eid for eid in shot.evidence_ids if next(e for e in research.get("evidence", []) if e["id"] == eid).get("verification") != "verified"]
                if unverified:
                    raise ValueError(f"{shot.shot_id} cites evidence not verified for factual use: {', '.join(unverified)}")
        if name in {"capture", "edit"}:
            folder = self.project_dir / ("capture" if name == "capture" else "renders")
            if not any(p.is_file() and p.name not in {".gitkeep"} for p in folder.rglob("*")):
                raise ValueError(f"{name} stage requires real output files under {folder.relative_to(self.project_dir)}")
        if name == "delivery" and not delivery_packages:
            raise ValueError("Delivery requires delivery/package*.json; publication remains manual")
        if name == "delivery":
            package = json.loads(delivery_packages[0].read_text(encoding="utf-8"))
            required = ("video", "cover", "captions", "platform_copy", "software_page")
            if any(not package.get(field) for field in required) or package.get("manual_release_approval") != "pending":
                raise ValueError("Delivery package must include video, cover, captions, platform copy, software details, and keep release approval pending")
            for field in ("video", "cover", "captions"):
                target = (self.project_dir / package[field]).resolve()
                if self.project_dir.resolve() not in target.parents or not target.is_file():
                    raise ValueError(f"Delivery {field} must reference an existing file inside the project")

    def event(self, event: str, detail: dict) -> None:
        self.db.execute("INSERT INTO events(at,event,detail) VALUES(?,?,?)", (utcnow(), event, json.dumps(detail, ensure_ascii=False)))

    def record_model_run(self, provider: str, purpose: str, model: str, request_hash: str,
                         duration_ms: int, input_tokens: int | None = None,
                         output_tokens: int | None = None, actual_cost_usd: float | None = None,
                         status: str = "completed", error: str = "") -> None:
        started_at = (datetime.now(timezone.utc) - timedelta(milliseconds=max(0, duration_ms))).isoformat()
        self.db.execute(
            "INSERT INTO model_runs(provider,purpose,model,request_hash,started_at,duration_ms,input_tokens,output_tokens,actual_cost_usd,status,error) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (provider, purpose, model, request_hash, started_at, duration_ms, input_tokens, output_tokens, actual_cost_usd, status, error),
        )
        self.event("model_run." + status, {"provider": provider, "purpose": purpose, "model": model, "request_hash": request_hash, "duration_ms": duration_ms, "actual_cost_usd": actual_cost_usd})
        self.db.commit()

    def close(self):
        self.db.close()
