from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

from .github_api import collect_repository, parse_repo_url
from .store import STAGES, Store


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def init_project(repo_url: str, root: Path) -> Path:
    _, repo, canonical = parse_repo_url(repo_url)
    owner = parse_repo_url(repo_url)[0]
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", f"{owner}-{repo}").strip("-").lower()
    dest = root / slug
    dest.mkdir(parents=True, exist_ok=True)
    store = Store(dest)
    store.initialize(slug, canonical, f"{owner}/{repo}")
    for d in ["research", "knowledge", "safety", "validation", "positioning", "storyboard", "capture", "assets", "voice", "scripts", "renders", "subtitles", "covers", "qa", "delivery", "feedback", "human-tasks"]:
        (dest / d).mkdir(exist_ok=True)
    write_json(dest / "knowledge" / "claims.json", {"schema_version": 1, "claims": [], "instructions": "Add claims with evidence_ids. Inference and unverified claims must not be used as factual narration."})
    write_json(dest / "research" / "external-sources-template.json", {"schema_version": 1, "official_documentation": [], "official_demos": [], "user_reviews": [], "competitors": [], "license_analysis": [], "items": [{"url": "", "source_type": "official|user_feedback|competitor", "claim": "", "version": "", "acquired_at": "", "verification": "not_verified"}], "instructions": "Record source URLs and dates. Treat user reviews as anecdotal and never present competitor claims as verified product facts."})
    write_json(dest / "positioning" / "angles-template.json", {"angles": [], "score_dimensions": ["demand_strength", "pain_prevalence", "novelty", "visual_appeal", "comprehension_ease", "save_value", "share_value", "download_potential", "asset_difficulty"], "each_score_range": "1-5", "require_evidence_ids": True})
    write_json(dest / "storyboard" / "plan-template.json", {"schema_version": 1, "software_name": f"{owner}/{repo}", "target_platforms": [], "target_duration_seconds": 45, "selected_angle": None, "storyboard": [], "narration": "", "publishing_copy": {}, "distribution_page": {}, "requires_human_review": True})
    write_json(dest / "storyboard" / "capture-map-template.json", {"schema_version": 1, "output": "renders/final.mp4", "voiceover": None, "music": None, "music_rights": "none", "cover_second": 1, "brand": "ohoo.fyi", "shots": {"<shot-id>": {"source": "capture/recording.mkv", "source_start": 0, "duration_seconds": 6, "focus": [0.5, 0.5], "caption": "Describe what the reviewed clip visibly shows", "asset_rights": "<original|authorized|public_domain>", "rights_source": "Record the authorization or creator/source URL"}}})
    write_json(dest / "safety" / "review-template.json", {"reviewed_by": "", "reviewed_at": "", "software_version": "", "scope_authorized": False, "sandbox_profile": "", "network_policy": {"egress": "deny-by-default", "enforcement": "vm-firewall|vlan-firewall|isolated-vswitch", "allowed_hosts": []}, "sensitive_access_blocked": False, "shared_folders": [], "clipboard_sharing": True, "snapshot_restore": False, "resource_limits": {}, "findings": [], "commercial_redistribution": "unknown", "decision": "pending"})
    write_json(dest / "validation" / "report-template.json", {"tested_version": "", "environment": "", "test_scope": [], "results": [], "evidence_ids": [], "decision": "pending"})
    write_json(dest / "qa" / "review-template.json", {"reviewer": "", "reviewed_at": "", "evidence_checked": False, "privacy_checked": False, "visual_quality_checked": False, "claim_overstatement_checked": False, "errors": [], "decision": "pending"})
    write_json(dest / "delivery" / "package-template.json", {"video": "", "cover": "", "captions": "", "platform_copy": {}, "software_page": {}, "manual_release_approval": "pending"})
    store.close()
    return dest


def research(project_dir: Path) -> Path:
    store = Store(project_dir)
    project = store.project()
    payload = collect_repository(project["repo_url"])
    out = project_dir / "research" / "repository.json"
    write_json(out, payload)
    store.set_stage("research", "done", "Public GitHub metadata, tree, README, releases, issues collected.")
    store.close()
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="github-content", description="Resumable GitHub software research and short-video production workflow")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("init", help="create a project workspace from a GitHub repository URL")
    p.add_argument("repo_url"); p.add_argument("--root", type=Path, default=Path("projects"))
    p = sub.add_parser("research", help="collect public GitHub repository evidence")
    p.add_argument("project_dir", type=Path)
    p = sub.add_parser("status", help="show durable project and stage status")
    p.add_argument("project_dir", type=Path)
    p = sub.add_parser("stage", help="checkpoint a stage after its outputs are reviewed")
    p.add_argument("project_dir", type=Path); p.add_argument("stage", choices=STAGES); p.add_argument("status", choices=["pending", "in_progress", "blocked", "done"]); p.add_argument("--note", default="")
    p = sub.add_parser("task", help="list human capture/review tasks")
    p.add_argument("project_dir", type=Path)
    p = sub.add_parser("task-add", help="create a manual capture/review task")
    p.add_argument("project_dir", type=Path); p.add_argument("task_id"); p.add_argument("title"); p.add_argument("--reason", required=True); p.add_argument("--what", required=True); p.add_argument("--steps", required=True, help="Instructions separated with | "); p.add_argument("--composition", required=True); p.add_argument("--phone-recording", action="store_true")
    p = sub.add_parser("task-update", help="update a manual task status")
    p.add_argument("project_dir", type=Path); p.add_argument("task_id"); p.add_argument("status", choices=["open", "in_progress", "done", "blocked"])
    p = sub.add_parser("feedback-add", help="record observed public content performance metrics")
    p.add_argument("project_dir", type=Path); p.add_argument("platform"); p.add_argument("content_id"); p.add_argument("--published-at"); p.add_argument("--views", type=int); p.add_argument("--likes", type=int); p.add_argument("--comments", type=int); p.add_argument("--saves", type=int); p.add_argument("--shares", type=int); p.add_argument("--downloads", type=int); p.add_argument("--watch-time-seconds", type=float); p.add_argument("--source-note", default="")
    p = sub.add_parser("feedback-report", help="summarize the latest observed metrics per published item")
    p.add_argument("project_dir", type=Path)
    p = sub.add_parser("model-usage", help="report recorded model calls, durations, tokens, and known costs")
    p.add_argument("project_dir", type=Path)
    p = sub.add_parser("artifacts", help="list content-addressed project artifacts")
    p.add_argument("project_dir", type=Path)
    p = sub.add_parser("render", help="render an evidence-linked storyboard manifest")
    p.add_argument("project_dir", type=Path); p.add_argument("manifest", type=Path)
    p = sub.add_parser("manifest-build", help="map reviewed footage to a storyboard and create a rights/provenance-pinned render manifest")
    p.add_argument("project_dir", type=Path); p.add_argument("plan"); p.add_argument("asset_map"); p.add_argument("output"); p.add_argument("--overwrite", action="store_true")
    p = sub.add_parser("qa-check", help="run technical video checks (human visual review is still required)")
    p.add_argument("video", type=Path); p.add_argument("--project-dir", type=Path, help="store QA artifacts under this project's qa/ folder")
    p = sub.add_parser("audio-audit", help="transcribe audio locally with Whisper and compare against narration")
    p.add_argument("project_dir", type=Path); p.add_argument("audio_file"); p.add_argument("model_file"); p.add_argument("output_file"); p.add_argument("--language", default="zh"); p.add_argument("--expected-text-file"); p.add_argument("--max-error-rate", type=float, default=0.12); p.add_argument("--queue-seconds", type=int, default=30)
    p = sub.add_parser("subtitle-audit", help="compare delivered captions with timestamped local Whisper output")
    p.add_argument("project_dir", type=Path); p.add_argument("captions_file"); p.add_argument("speech_report"); p.add_argument("output_file"); p.add_argument("--max-error-rate", type=float, default=0.12)
    p = sub.add_parser("web-explore", help="explore a site through an approved isolated remote Playwright runtime")
    p.add_argument("project_dir", type=Path); p.add_argument("actions_file"); p.add_argument("output_dir"); p.add_argument("--endpoint-env", default="GITHUB_CONTENT_PLAYWRIGHT_WS")
    p = sub.add_parser("source-add", help="append a dated external research source without treating it as verified automatically")
    p.add_argument("project_dir", type=Path); p.add_argument("source_id"); p.add_argument("source_type", choices=["official", "user_feedback", "competitor", "license"]); p.add_argument("url"); p.add_argument("claim"); p.add_argument("--version"); p.add_argument("--verification", choices=["not_verified", "partial", "verified"], default="not_verified")
    p = sub.add_parser("package-build", help="assemble a reviewable delivery package; never publishes it")
    p.add_argument("project_dir", type=Path); p.add_argument("plan", type=Path); p.add_argument("qa_report"); p.add_argument("--video", required=True); p.add_argument("--cover", required=True); p.add_argument("--captions", required=True); p.add_argument("--speech-qa"); p.add_argument("--subtitle-qa")
    p = sub.add_parser("tts", help="synthesize with a configured local provider; Piper is the default")
    p.add_argument("project_dir", type=Path); p.add_argument("text_file"); p.add_argument("output_wav"); p.add_argument("--provider", choices=["piper", "melo", "sapi"], default="piper"); p.add_argument("--voice"); p.add_argument("--rate", type=int, default=0); p.add_argument("--volume", type=int, default=100)
    p.add_argument("--python-executable"); p.add_argument("--model"); p.add_argument("--config"); p.add_argument("--model-card"); p.add_argument("--extra-models-dir"); p.add_argument("--data-dir"); p.add_argument("--sentence-silence", type=float, default=0.2); p.add_argument("--length-scale", type=float, default=1.0)
    p.add_argument("--source-dir"); p.add_argument("--hf-home"); p.add_argument("--checkpoint"); p.add_argument("--language", default="ZH"); p.add_argument("--speaker", default="ZH"); p.add_argument("--speed", type=float, default=1.0); p.add_argument("--seed", type=int, default=42)
    p = sub.add_parser("record", help="capture the approved test desktop; requires the safety stage to be approved")
    p.add_argument("project_dir", type=Path); p.add_argument("output"); p.add_argument("--seconds", type=int, required=True); p.add_argument("--fps", type=int, default=60)
    p = sub.add_parser("fetch-source", help="fetch a public HTTPS research page (size and host restricted)")
    p.add_argument("project_dir", type=Path); p.add_argument("source_id"); p.add_argument("source_type", choices=["official", "user_feedback", "competitor", "license"]); p.add_argument("url")
    p = sub.add_parser("analyze", help="analyze evidence with Codex subscription by default, or an optional API provider")
    p.add_argument("project_dir", type=Path); p.add_argument("--provider", choices=["codex", "openai-compatible"], default="codex"); p.add_argument("--endpoint"); p.add_argument("--model", default=""); p.add_argument("--api-key-env", default="GITHUB_CONTENT_MODEL_API_KEY")
    p = sub.add_parser("plan", help="create an evidence-constrained storyboard with Codex by default")
    p.add_argument("project_dir", type=Path); p.add_argument("--provider", choices=["codex", "openai-compatible"], default="codex"); p.add_argument("--endpoint"); p.add_argument("--model", default=""); p.add_argument("--api-key-env", default="GITHUB_CONTENT_MODEL_API_KEY"); p.add_argument("--overwrite", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.cmd == "init":
            path = init_project(args.repo_url, args.root)
            print(path.resolve())
            return 0
        if args.cmd == "qa-check":
            from .rendering import create_contact_sheet, quality_check, scene_audit
            video_path = args.video.resolve()
            qa_root = (args.project_dir.resolve() / "qa") if args.project_dir else (video_path.parent / "qa")
            if args.project_dir and args.project_dir.resolve() not in video_path.parents:
                raise ValueError("Video must be inside the selected project")
            report = quality_check(args.video)
            sheet = qa_root / "framecheck" / f"{args.video.stem}-contact-sheet.jpg"
            create_contact_sheet(args.video, sheet)
            report["contact_sheet"] = sheet.relative_to(args.project_dir.resolve()).as_posix() if args.project_dir else str(sheet)
            report["scene_audit"] = scene_audit(args.video, qa_root / "scenes")
            report_path = qa_root / f"technical-{args.video.stem}.json"
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report["report_path"] = report_path.relative_to(args.project_dir.resolve()).as_posix() if args.project_dir else str(report_path)
            write_json(report_path, report)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 1 if report["errors"] else 0
        if args.cmd == "audio-audit":
            from .speech import audit_audio
            report = audit_audio(args.project_dir, args.audio_file, args.model_file, args.output_file, args.language, args.expected_text_file, args.max_error_rate, args.queue_seconds)
            if not report.get("cached"):
                local_store = Store(args.project_dir)
                local_store.record_model_run("whisper.cpp", "speech-audit", report["model"], report["request_hash"], report["duration_ms"], actual_cost_usd=0.0)
                local_store.close()
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0
        if args.cmd == "subtitle-audit":
            from .speech import audit_subtitles
            report = audit_subtitles(args.project_dir, args.captions_file, args.speech_report, args.output_file, args.max_error_rate)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 1 if report["decision"] == "needs_review" else 0
        if args.cmd == "web-explore":
            from .web_automation import explore_web
            browser_store = Store(args.project_dir)
            if browser_store.stage_status("safety") != "done":
                browser_store.close()
                raise ValueError("Web exploration is disabled until the project safety review passes")
            try:
                report = explore_web(args.project_dir, args.actions_file, args.output_dir, args.endpoint_env)
                browser_store.event("web.exploration_completed" if not report["failed"] else "web.exploration_failed",
                                    {"actions_file": report["actions_file"], "duration_ms": report["duration_ms"],
                                     "failed": report["failed"], "blocked_requests": len(report["blocked_requests"])})
                browser_store.db.commit()
            finally:
                browser_store.close()
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 1 if report["failed"] else 0
        store = Store(args.project_dir)
        if args.cmd == "research":
            print(research(args.project_dir).resolve())
        elif args.cmd == "render":
            from .rendering import render as render_video
            print(json.dumps(render_video(args.project_dir, args.manifest), ensure_ascii=False, indent=2))
        elif args.cmd == "manifest-build":
            from .manifest import build_render_manifest
            path = build_render_manifest(args.project_dir, args.plan, args.asset_map, args.output, args.overwrite)
            store.event("render_manifest.created", {"path": path.relative_to(args.project_dir.resolve()).as_posix()})
            store.db.commit()
            print(path.resolve())
        elif args.cmd == "status":
            print(json.dumps({"project": store.project(), "stages": store.stage_rows()}, ensure_ascii=False, indent=2))
        elif args.cmd == "stage":
            store.set_stage(args.stage, args.status, args.note)
            print(f"{args.stage}: {args.status}")
        elif args.cmd == "task":
            rows = store.db.execute("SELECT * FROM human_tasks ORDER BY created_at").fetchall()
            print(json.dumps([dict(r) for r in rows], ensure_ascii=False, indent=2))
        elif args.cmd == "task-add":
            from .models import HumanTask
            task = HumanTask(task_id=args.task_id, title=args.title, reason=args.reason, what_to_capture=args.what,
                             operating_steps=[s.strip() for s in args.steps.split("|") if s.strip()], composition=args.composition,
                             phone_screen_recording=args.phone_recording,
                             acceptance=["No personal information, credentials, or unrelated notifications visible", "Show actual software behavior", "Keep original unedited recording"])
            store.db.execute("INSERT INTO human_tasks(id,title,reason,instructions,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?)", (task.task_id, task.title, task.reason, task.model_dump_json(), "open", task.created_at.isoformat(), task.created_at.isoformat()))
            store.event("human_task.created", {"task_id": task.task_id})
            store.db.commit()
            print(task.model_dump_json(indent=2))
        elif args.cmd == "task-update":
            cur = store.db.execute("UPDATE human_tasks SET status=?,updated_at=datetime('now') WHERE id=?", (args.status, args.task_id))
            if cur.rowcount == 0:
                raise ValueError(f"Unknown human task: {args.task_id}")
            store.event("human_task.updated", {"task_id": args.task_id, "status": args.status})
            store.db.commit()
            print(f"{args.task_id}: {args.status}")
        elif args.cmd == "feedback-add":
            metrics = [args.views, args.likes, args.comments, args.saves, args.shares, args.downloads]
            if any(value is not None and value < 0 for value in metrics) or (args.watch_time_seconds is not None and args.watch_time_seconds < 0):
                raise ValueError("Performance metrics cannot be negative")
            if all(value is None for value in metrics) and args.watch_time_seconds is None:
                raise ValueError("Provide at least one observed performance metric")
            store.db.execute("INSERT INTO performance_feedback(platform,content_id,published_at,observed_at,views,likes,comments,saves,shares,downloads,watch_time_seconds,source_note) VALUES(?,?,?,datetime('now'),?,?,?,?,?,?,?,?)", (args.platform, args.content_id, args.published_at, *metrics, args.watch_time_seconds, args.source_note))
            store.event("performance_feedback.recorded", {"platform": args.platform, "content_id": args.content_id})
            store.db.commit()
            print("feedback recorded")
        elif args.cmd == "feedback-report":
            rows = [dict(r) for r in store.db.execute("SELECT * FROM performance_feedback ORDER BY observed_at")]
            latest = {}
            for row in rows:
                latest[(row["platform"], row["content_id"])] = row
            content = []
            grouped = {}
            for row in latest.values():
                views = row["views"] or 0
                row["save_rate"] = round(row["saves"] / views, 4) if views and row["saves"] is not None else None
                row["share_rate"] = round(row["shares"] / views, 4) if views and row["shares"] is not None else None
                content.append(row)
                grouped.setdefault(row["platform"], []).append(row)
            report = {"items": sorted(content, key=lambda r: (r["platform"], r["content_id"])), "platforms": {}}
            for platform, items in grouped.items():
                views = sum(item["views"] or 0 for item in items)
                report["platforms"][platform] = {"content_count": len(items), "views": views,
                    "likes": sum(item["likes"] or 0 for item in items), "comments": sum(item["comments"] or 0 for item in items),
                    "saves": sum(item["saves"] or 0 for item in items), "shares": sum(item["shares"] or 0 for item in items),
                    "downloads": sum(item["downloads"] or 0 for item in items), "weighted_save_rate": round(sum(item["saves"] or 0 for item in items) / views, 4) if views else None,
                    "weighted_share_rate": round(sum(item["shares"] or 0 for item in items) / views, 4) if views else None}
            print(json.dumps(report, ensure_ascii=False, indent=2))
        elif args.cmd == "model-usage":
            rows = [dict(row) for row in store.db.execute("SELECT provider,purpose,model,request_hash,started_at,duration_ms,input_tokens,output_tokens,actual_cost_usd,status,error FROM model_runs ORDER BY started_at")]
            report = {"calls": len(rows), "duration_ms": sum(row["duration_ms"] for row in rows), "input_tokens": sum(row["input_tokens"] or 0 for row in rows), "output_tokens": sum(row["output_tokens"] or 0 for row in rows), "known_cost_usd": sum(row["actual_cost_usd"] or 0 for row in rows), "cost_complete": all(row["actual_cost_usd"] is not None for row in rows), "runs": rows}
            print(json.dumps(report, ensure_ascii=False, indent=2))
        elif args.cmd == "artifacts":
            rows = store.db.execute("SELECT kind,path,sha256,created_at FROM artifacts ORDER BY created_at,path").fetchall()
            print(json.dumps([dict(r) for r in rows], ensure_ascii=False, indent=2))
        elif args.cmd == "source-add":
            from datetime import datetime, timezone
            research_path = args.project_dir / "research" / "repository.json"
            data = json.loads(research_path.read_text(encoding="utf-8"))
            if any(item.get("id") == args.source_id for item in data.setdefault("evidence", [])):
                raise ValueError(f"Evidence ID already exists: {args.source_id}")
            data["evidence"].append({"id": args.source_id, "claim": args.claim, "source_type": args.source_type, "source_url": args.url, "version": args.version, "acquired_at": datetime.now(timezone.utc).isoformat(), "verification": args.verification, "notes": "Added by operator; source contents have not been fetched by this command."})
            write_json(research_path, data)
            store.event("research.evidence_added", {"id": args.source_id, "source_type": args.source_type, "verification": args.verification})
            store.db.commit()
            print(f"Added evidence {args.source_id} ({args.verification})")
        elif args.cmd == "package-build":
            from .deliverables import build_delivery_package
            plan_path = args.plan if args.plan.is_absolute() else args.project_dir / args.plan
            print(build_delivery_package(args.project_dir, plan_path, args.video, args.cover, args.captions, args.qa_report, args.speech_qa, args.subtitle_qa).resolve())
        elif args.cmd == "tts":
            from .tts import synthesize_melo, synthesize_piper, synthesize_sapi
            if args.provider == "sapi":
                result = synthesize_sapi(args.project_dir, args.text_file, args.output_wav, args.voice, args.rate, args.volume)
            elif args.provider == "melo":
                result = synthesize_melo(args.project_dir, args.text_file, args.output_wav, args.python_executable, args.source_dir, args.hf_home, args.config, args.checkpoint, args.language, args.speaker, args.speed, args.seed)
            else:
                result = synthesize_piper(args.project_dir, args.text_file, args.output_wav, args.python_executable, args.model, args.config, args.extra_models_dir, args.data_dir, args.model_card, args.sentence_silence, args.length_scale)
            if not result.get("cached"):
                model_name = result.get("model") or result.get("voice") or "configured-local-model"
                store.record_model_run(result.get("provider", args.provider), "tts-synthesis", model_name,
                                       result.get("request_hash", ""), result.get("duration_ms", 0), actual_cost_usd=0.0)
            print(json.dumps(result, ensure_ascii=False, indent=2))
        elif args.cmd == "record":
            if store.stage_status("safety") != "done":
                raise ValueError("Screen capture is disabled until the project safety review passes")
            from .capture import record_desktop
            print(record_desktop(args.project_dir, args.output, args.seconds, args.fps))
        elif args.cmd == "fetch-source":
            from .web_sources import fetch_source
            fetched = fetch_source(args.project_dir, args.source_id, args.url, args.source_type)
            store.event("research.source_fetched", {"id": args.source_id, "url": args.url, "type": args.source_type, "artifact": fetched.relative_to(args.project_dir).as_posix()})
            store.db.commit()
            print(fetched.resolve())
        elif args.cmd == "analyze":
            from .analysis import analyze as analyze_research
            print(analyze_research(args.project_dir, args.endpoint, args.model, os.environ.get(args.api_key_env), args.provider).resolve())
        elif args.cmd == "plan":
            from .planning import create_plan
            print(create_plan(args.project_dir, args.endpoint, args.model, os.environ.get(args.api_key_env), args.overwrite, args.provider).resolve())
        store.close()
        return 0
    except (ValueError, OSError, RuntimeError) as exc:
        if "store" in locals():
            store.close()
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
