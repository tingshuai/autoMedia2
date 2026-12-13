import json
import hashlib
import contextlib
import io
import tempfile
import unittest
import unicodedata
from unittest import mock
from pathlib import Path

from github_content.github_api import parse_repo_url
from github_content import github_api
from github_content.store import STAGES, Store
from github_content.validation import validate_claim_archive
from github_content.deliverables import build_delivery_package
from github_content.rendering import _srt_time
from github_content.cli import main
from github_content.web_sources import _TextExtractor, _public_https_url
from github_content import web_sources
from github_content import analysis as analysis_module
from github_content import planning as planning_module
from github_content.rendering import _wrap_caption, scene_audit
from github_content.speech import _edit_distance, _file_sha256, _norm, audit_audio, audit_subtitles
from github_content import codex_provider
from github_content.tts import _request_hash, _sha256_file, synthesize_melo
from github_content.web_automation import explore_web
from github_content.manifest import build_render_manifest
from github_content.rendering import render as render_video


class RepoUrlTests(unittest.TestCase):
    def test_subtitle_timecode_is_srt_compatible(self):
        self.assertEqual(_srt_time(65.432), "00:01:05,432")

    def test_external_source_parser_omits_scripts_and_keeps_title(self):
        parser = _TextExtractor()
        parser.feed("<title>Official Docs</title><p>Useful text</p><script>secret()</script><a href='/guide'>Guide</a>")
        self.assertEqual(" ".join(parser.title_parts), "Official Docs")
        self.assertIn("Useful text", " ".join(parser.parts))
        self.assertNotIn("secret()", " ".join(parser.parts))

    def test_external_source_rejects_plain_http(self):
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            _public_https_url("http://example.com/docs")

    def test_external_fetch_persists_partial_evidence_and_page_digest(self):
        class Headers:
            def get_content_type(self): return "text/html"
            def get_content_charset(self): return "utf-8"
        class Response:
            headers = Headers()
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def read(self, count): return b"<title>Docs</title><p>Evidence text</p>"
        class Opener:
            def open(self, *args, **kwargs): return Response()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); (root / "research").mkdir()
            (root / "research" / "repository.json").write_text(json.dumps({"evidence": []}), encoding="utf-8")
            with mock.patch.object(web_sources, "_public_https_url", return_value=__import__("urllib.parse").parse.urlparse("https://docs.example.test")), mock.patch.object(web_sources.urllib.request, "build_opener", return_value=Opener()):
                output = web_sources.fetch_source(root, "docs-1", "https://docs.example.test/start", "official")
            record = json.loads(output.read_text(encoding="utf-8"))
            research = json.loads((root / "research" / "repository.json").read_text(encoding="utf-8"))
            self.assertEqual(record["title"], "Docs")
            self.assertEqual(record["verification"], "partial")
            self.assertEqual(research["evidence"][0]["id"], "docs-1")

    def test_normalizes_repository_url(self):
        self.assertEqual(parse_repo_url("https://github.com/owner/project.git")[2], "https://github.com/owner/project")

    def test_rejects_non_github_url(self):
        with self.assertRaises(ValueError):
            parse_repo_url("https://example.com/owner/project")

    def test_rejects_profile_url(self):
        with self.assertRaises(ValueError):
            parse_repo_url("https://github.com/owner")

    def test_repository_collection_pins_source_sample_to_tree_commit(self):
        readme = {"path": "README.md", "content": "IyBUZXN0"}
        responses = {
            "https://api.github.com/repos/acme/demo": {"full_name": "acme/demo", "default_branch": "main", "license": {"spdx_id": "MIT"}, "topics": []},
            "https://api.github.com/repos/acme/demo/git/trees/main?recursive=1": {"sha": "abc123", "tree": [{"path": "src/main.py", "type": "blob", "size": 20}]},
            "https://api.github.com/repos/acme/demo/readme": readme,
            "https://api.github.com/repos/acme/demo/releases?per_page=10": [],
            "https://api.github.com/repos/acme/demo/issues?state=all&per_page=30&sort=updated&direction=desc": [],
            "https://raw.githubusercontent.com/acme/demo/abc123/src/main.py": "print('hello')",
        }
        with mock.patch.object(github_api, "_get", side_effect=lambda url, **kwargs: responses[url]):
            result = github_api.collect_repository("https://github.com/acme/demo")
        self.assertEqual(result["source_samples"][0]["content_excerpt"], "print('hello')")
        self.assertIn("/blob/abc123/src/main.py", result["source_samples"][0]["url"])


class WorkflowTests(unittest.TestCase):
    def test_scene_audit_caches_scene_keyframes_by_video_hash(self):
        video = self.root / "renders" / "clip.mp4"
        video.parent.mkdir(exist_ok=True); video.write_bytes(b"video fixture")
        output_dir = self.root / "qa" / "scenes"
        def run(args, **kwargs):
            frame_pattern = Path(args[-1])
            frame_pattern.parent.mkdir(parents=True, exist_ok=True)
            frame_pattern.parent.joinpath("scene-001.jpg").write_bytes(b"scene fixture")
            return __import__("subprocess").CompletedProcess(args, 0, "", "[Parsed_showinfo] pts_time:1.250\n")
        with mock.patch("github_content.rendering.subprocess.run", side_effect=run) as mocked:
            first = scene_audit(video, output_dir)
            second = scene_audit(video, output_dir)
        self.assertEqual(first["scene_change_count"], 1)
        self.assertEqual(first["scene_timestamps_seconds"], [1.25])
        self.assertFalse(first["cached"])
        self.assertTrue(second["cached"])
        self.assertEqual(mocked.call_count, 1)

    def _write_render_inputs(self):
        research = {"evidence": [{"id": "tested-1", "verification": "verified", "source_type": "tested"}]}
        (self.root / "research" / "repository.json").write_text(json.dumps(research), encoding="utf-8")
        plan_shots = [{"shot_id": f"shot-{i}", "purpose": "Show tested feature", "feature": "feature", "user_pain": "pain", "evidence_ids": ["tested-1"], "visual_description": "Recorded feature", "capture_method": "screen_recording", "duration_seconds": 6, "narration": "Verified narration"} for i in range(1, 6)]
        (self.root / "storyboard" / "plan.json").write_text(json.dumps({"schema_version": 1, "software_name": "Demo", "selected_angle": {"title": "Angle", "user_pain": "Pain", "user_value": "Value", "hook": "Hook", "selected": True}, "storyboard": plan_shots}), encoding="utf-8")
        recording = self.root / "capture" / "screen.mkv"; recording.write_bytes(b"approved test footage")
        shot_assets = {f"shot-{i}": {"source": "capture/screen.mkv", "source_start": i, "caption": "Verified feature", "asset_rights": "original", "rights_source": "Recorded by project team during the authorized test"} for i in range(1, 6)}
        (self.root / "storyboard" / "capture-map.json").write_text(json.dumps({"schema_version": 1, "shots": shot_assets}), encoding="utf-8")

    def test_manifest_builder_pins_evidence_rights_and_source_hashes(self):
        self._write_render_inputs()
        manifest_path = build_render_manifest(self.root, "storyboard/plan.json", "storyboard/capture-map.json", "storyboard/render-manifest.json")
        result = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(len(result["shots"]), 5)
        self.assertEqual(result["shots"][0]["asset_rights"], "original")
        self.assertEqual(len(result["shots"][0]["source_sha256"]), 64)
        self.assertEqual(len(result["source_plan_sha256"]), 64)

    def test_render_rejects_source_changed_after_manifest_mapping(self):
        self._write_render_inputs()
        manifest_path = build_render_manifest(self.root, "storyboard/plan.json", "storyboard/capture-map.json", "storyboard/render-manifest.json")
        (self.root / "capture" / "screen.mkv").write_bytes(b"changed footage")
        with self.assertRaisesRegex(ValueError, "source footage changed"):
            render_video(self.root, manifest_path)

    def test_manifest_builder_refuses_to_overwrite_a_source_asset(self):
        self._write_render_inputs()
        mapping_path = self.root / "storyboard" / "capture-map.json"
        mapping = json.loads(mapping_path.read_text(encoding="utf-8"))
        (self.root / "capture" / "screen.mp4").write_bytes(b"approved test footage")
        for shot in mapping["shots"].values():
            shot["source"] = "capture/screen.mp4"
        mapping["output"] = "capture/screen.mp4"
        mapping_path.write_text(json.dumps(mapping), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "cannot overwrite"):
            build_render_manifest(self.root, "storyboard/plan.json", "storyboard/capture-map.json", "storyboard/render-manifest.json")

    def test_web_exploration_requires_approved_review_and_host_allowlist(self):
        (self.root / "safety").mkdir(exist_ok=True); (self.root / "storyboard").mkdir(exist_ok=True)
        action_file = self.root / "storyboard" / "actions.json"
        action_file.write_text(json.dumps([{"type": "goto", "url": "https://not-allowed.example/"}]), encoding="utf-8")
        review = {"decision": "approved", "scope_authorized": True, "sensitive_access_blocked": True,
                  "shared_folders": [], "clipboard_sharing": False, "snapshot_restore": True,
                  "resource_limits": {"memory_mb": 2048}, "sandbox_profile": "isolated-playwright-vm",
                  "network_policy": {"egress": "deny-by-default", "enforcement": "vm-firewall", "allowed_hosts": ["docs.example"]}}
        (self.root / "safety" / "review.json").write_text(json.dumps(review), encoding="utf-8")
        with mock.patch.dict("os.environ", {"GITHUB_CONTENT_PLAYWRIGHT_WS": "ws://127.0.0.1:3000"}):
            with self.assertRaisesRegex(ValueError, "not allowlisted"):
                explore_web(self.root, "storyboard/actions.json", "capture/exploration")

    def test_web_exploration_never_accepts_credential_field_actions(self):
        (self.root / "safety").mkdir(exist_ok=True); (self.root / "storyboard").mkdir(exist_ok=True)
        (self.root / "storyboard" / "actions.json").write_text(json.dumps([{"type": "fill", "selector": "input[type=password]", "value": "dummy", "data_classification": "synthetic"}]), encoding="utf-8")
        review = {"decision": "approved", "scope_authorized": True, "sensitive_access_blocked": True,
                  "shared_folders": [], "clipboard_sharing": False, "snapshot_restore": True,
                  "resource_limits": {"memory_mb": 2048}, "sandbox_profile": "isolated-playwright-vm",
                  "network_policy": {"egress": "deny-by-default", "enforcement": "vm-firewall", "allowed_hosts": ["docs.example"]}}
        (self.root / "safety" / "review.json").write_text(json.dumps(review), encoding="utf-8")
        with mock.patch.dict("os.environ", {"GITHUB_CONTENT_PLAYWRIGHT_WS": "ws://127.0.0.1:3000"}):
            with self.assertRaisesRegex(ValueError, "credential-like"):
                explore_web(self.root, "storyboard/actions.json", "capture/exploration")

    def test_web_exploration_persists_failure_when_optional_client_is_missing(self):
        (self.root / "safety").mkdir(exist_ok=True); (self.root / "storyboard").mkdir(exist_ok=True)
        (self.root / "storyboard" / "actions.json").write_text(json.dumps([{"type": "goto", "url": "https://docs.example/"}]), encoding="utf-8")
        review = {"decision": "approved", "scope_authorized": True, "sensitive_access_blocked": True,
                  "shared_folders": [], "clipboard_sharing": False, "snapshot_restore": True,
                  "resource_limits": {"memory_mb": 2048}, "sandbox_profile": "isolated-playwright-vm",
                  "network_policy": {"egress": "deny-by-default", "enforcement": "vm-firewall", "allowed_hosts": ["docs.example"]}}
        (self.root / "safety" / "review.json").write_text(json.dumps(review), encoding="utf-8")
        original_import = __import__
        def no_playwright(name, *args, **kwargs):
            if name == "playwright.async_api":
                raise ImportError("not installed")
            return original_import(name, *args, **kwargs)
        with mock.patch.dict("os.environ", {"GITHUB_CONTENT_PLAYWRIGHT_WS": "ws://127.0.0.1:3000"}), mock.patch("builtins.__import__", side_effect=no_playwright):
            report = explore_web(self.root, "storyboard/actions.json", "capture/exploration")
        self.assertTrue(report["failed"])
        self.assertIn("RuntimeError", report["session_error"])
        self.assertTrue((self.root / "capture" / "exploration" / "exploration-report.json").is_file())

    def test_subtitle_audit_compares_asr_text_and_checks_timeline_coverage(self):
        (self.root / "subtitles").mkdir(exist_ok=True); (self.root / "qa").mkdir(exist_ok=True)
        (self.root / "subtitles" / "final.srt").write_text("1\n00:00:00,000 --> 00:00:02,000\n桌面上有角色\n", encoding="utf-8")
        (self.root / "qa" / "speech.json").write_text(json.dumps({"transcript": "桌面上有角色", "segments": [{"start_ms": 0, "end_ms": 2000, "text": "桌面上有角色"}]}), encoding="utf-8")
        report = audit_subtitles(self.root, "subtitles/final.srt", "qa/speech.json", "qa/subtitle-audit.json")
        self.assertEqual(report["decision"], "passed_automated_checks")
        self.assertEqual(report["character_error_rate"], 0)
        self.assertEqual(report["caption_timeline_coverage"], 1.0)
        self.assertTrue(report["requires_human_listening_and_visual_sync_review"])

    def test_subtitle_audit_flags_gap_and_overlap(self):
        (self.root / "subtitles").mkdir(exist_ok=True); (self.root / "qa").mkdir(exist_ok=True)
        (self.root / "subtitles" / "final.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\n桌面\n\n2\n00:00:00,500 --> 00:00:01,500\n角色\n", encoding="utf-8")
        (self.root / "qa" / "speech.json").write_text(json.dumps({"transcript": "桌面上有一个角色一直在显示", "segments": [{"start_ms": 0, "end_ms": 10000, "text": "桌面上有一个角色一直在显示"}]}), encoding="utf-8")
        report = audit_subtitles(self.root, "subtitles/final.srt", "qa/speech.json", "qa/subtitle-audit.json")
        self.assertEqual(report["decision"], "needs_review")
        self.assertTrue(any("overlaps" in error for error in report["errors"]))
        self.assertTrue(any("80%" in error for error in report["errors"]))

    def test_caption_wrap_respects_portrait_width_for_chinese(self):
        wrapped = _wrap_caption("桌面上实际显示了一个3D角色并记录了待机动画", 360, 48)
        self.assertGreater(len(wrapped.splitlines()), 1)
        self.assertTrue(all(sum(1 if unicodedata.east_asian_width(c) in {"F", "W", "A"} else 0.55 for c in line) <= 7.5 for line in wrapped.splitlines()))

    def test_speech_comparison_normalizes_punctuation_and_case(self):
        self.assertEqual(_edit_distance(_norm("Mate Engine，桌面角色"), _norm("mate engine 桌面角色")), 0)
        self.assertEqual(_edit_distance(_norm("桌面待机"), _norm("桌面动画")), 2)

    def test_audio_audit_reuses_matching_report_without_whisper_rerun(self):
        (self.root / "renders").mkdir(exist_ok=True); (self.root / "qa").mkdir(exist_ok=True)
        audio=self.root/'renders'/'video.mp4'; audio.write_bytes(b'audio fixture')
        model=self.root/'model.bin'; model.write_bytes(b'whisper fixture')
        expected_file=self.root/'scripts'/'expected.txt'; expected_file.parent.mkdir(exist_ok=True); expected_file.write_text('桌面上有角色。',encoding='utf-8')
        srt=self.root/'qa'/'audit.whisper.srt'; srt.write_text('1\n00:00:00,000 --> 00:00:01,000\n桌面上有角色。\n',encoding='utf-8')
        output=self.root/'qa'/'audit.json'
        request=__import__('hashlib').sha256()
        parts=(_file_sha256(audio).encode(),_file_sha256(model).encode(),b'\xe6\xa1\x8c\xe9\x9d\xa2\xe4\xb8\x8a\xe6\x9c\x89\xe8\xa7\x92\xe8\x89\xb2\xe3\x80\x82',b'zh',b'0.12',b'30')
        for part in parts:
            request.update(len(part).to_bytes(8,'big')); request.update(part)
        output.write_text(json.dumps({'request_hash':request.hexdigest(),'whisper_srt_sha256':_file_sha256(srt)}),encoding='utf-8')
        with mock.patch('github_content.speech.subprocess.run') as run:
            report=audit_audio(self.root,'renders/video.mp4',str(model),'qa/audit.json','zh','scripts/expected.txt')
        run.assert_not_called(); self.assertTrue(report['cached']); self.assertEqual(report['duration_ms'],0)

    def test_melo_requires_explicit_local_assets_and_does_not_auto_download(self):
        (self.root / "scripts").mkdir()
        (self.root / "scripts" / "narration.txt").write_text("本地测试旁白。", encoding="utf-8")
        source_dir = self.root / "melo-source"
        (source_dir / "melo").mkdir(parents=True)
        (source_dir / "melo" / "api.py").write_text("", encoding="utf-8")
        with mock.patch.dict("os.environ", {}, clear=True):
            with self.assertRaisesRegex(ValueError, "downloads are not performed"):
                synthesize_melo(self.root, "scripts/narration.txt", "voice/test.wav",
                                python_executable="python", source_dir=str(source_dir),
                                hf_home=str(self.root), config_file=str(self.root / "config.json"),
                                checkpoint_file=str(self.root / "checkpoint.pth"))

    def test_melo_reuses_matching_local_audio_cache(self):
        (self.root / "scripts").mkdir()
        text = self.root / "scripts" / "narration.txt"
        text.write_text("本地测试旁白。", encoding="utf-8")
        source_dir = self.root / "melo-source"
        (source_dir / "melo").mkdir(parents=True)
        (source_dir / "melo" / "api.py").write_text("", encoding="utf-8")
        cache = self.root / "hf-cache"; cache.mkdir()
        config = self.root / "config.json"; config.write_text("{}", encoding="utf-8")
        checkpoint = self.root / "checkpoint.pth"; checkpoint.write_bytes(b"weights")
        output = self.root / "voice" / "cached.wav"; output.parent.mkdir(); output.write_bytes(b"cached audio")
        request_hash = _request_hash({"provider": "melo", "text_sha256": _sha256_file(text), "model_sha256": _sha256_file(checkpoint), "config_sha256": _sha256_file(config), "language": "ZH", "speaker": "ZH", "speed": 0.9, "seed": 42})
        output.with_suffix(".json").write_text(json.dumps({"request_hash": request_hash, "provider": "MeloTTS local", "duration_ms": 2000, "output_sha256": _sha256_file(output)}), encoding="utf-8")
        with mock.patch.dict("os.environ", {}, clear=True), mock.patch("github_content.tts.subprocess.run") as run:
            result = synthesize_melo(self.root, "scripts/narration.txt", "voice/cached.wav", "python", str(source_dir), str(cache), str(config), str(checkpoint), speed=0.9)
        run.assert_not_called()
        self.assertTrue(result["cached"])
        self.assertEqual(result["duration_ms"], 0)

    def test_model_usage_persists_local_run_cost_and_timing(self):
        self.store.record_model_run("MeloTTS local", "tts-synthesis", "checkpoint.pth", "abc123", 1200, actual_cost_usd=0.0)
        row = self.store.db.execute("SELECT provider,purpose,request_hash,duration_ms,actual_cost_usd,status FROM model_runs").fetchone()
        self.assertEqual(tuple(row), ("MeloTTS local", "tts-synthesis", "abc123", 1200, 0.0, "completed"))

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = Store(self.root)
        self.store.initialize("owner-app", "https://github.com/owner/app", "owner/app")
        for name in ("research", "knowledge", "safety", "validation", "positioning", "storyboard", "capture", "renders", "qa", "delivery"):
            (self.root / name).mkdir(exist_ok=True)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_stages_are_persisted_and_ordered(self):
        with self.assertRaisesRegex(ValueError, "prerequisite"):
            self.store.set_stage("knowledge", "done")
        self.store.set_stage("research", "in_progress", "fetching")
        self.assertEqual(self.store.stage_status("research"), "in_progress")

    def test_safety_gate_requires_explicit_distribution_review(self):
        (self.root / "research" / "repository.json").write_text(json.dumps({"evidence": [{"id": "repo", "verification": "verified", "source_type": "official"}]}), encoding="utf-8")
        (self.root / "knowledge" / "claims.json").write_text(json.dumps({"schema_version": 1, "claims": [{"claim_id": "name", "statement": "Project is owner/app", "evidence_ids": ["repo"], "use_in_narration": True}]}), encoding="utf-8")
        self.store.set_stage("research", "done")
        self.store.set_stage("knowledge", "done")
        (self.root / "safety" / "review.json").write_text(json.dumps({"decision": "approved", "scope_authorized": True, "sensitive_access_blocked": True, "sandbox_profile": "isolated-vm", "network_policy": {"egress": "deny-by-default", "enforcement": "vm-firewall", "allowed_hosts": ["example.test"]}, "shared_folders": [], "clipboard_sharing": False, "snapshot_restore": True, "resource_limits": {"memory_mb": 4096}, "commercial_redistribution": "unknown"}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "distribution route"):
            self.store.set_stage("safety", "done")

    def test_record_command_refuses_capture_before_safety_approval(self):
        result = main(["record", str(self.root), "capture/take.mkv", "--seconds", "2"])
        self.assertEqual(result, 2)
        self.assertFalse((self.root / "capture" / "take.mkv").exists())

    def test_web_explore_command_refuses_before_safety_stage_done(self):
        result = main(["web-explore", str(self.root), "storyboard/actions.json", "capture/exploration"])
        self.assertEqual(result, 2)
        self.assertFalse((self.root / "capture" / "exploration").exists())

    def test_templates_cannot_satisfy_review_gates(self):
        (self.root / "safety" / "review-template.json").write_text("{}", encoding="utf-8")
        (self.root / "qa" / "review-template.json").write_text("{}", encoding="utf-8")
        (self.root / "delivery" / "package-template.json").write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Safety gate requires"):
            self.store._check_stage_gate("safety")
        with self.assertRaisesRegex(ValueError, "Independent QA gate requires"):
            self.store._check_stage_gate("independent_qa")
        with self.assertRaisesRegex(ValueError, "Delivery requires"):
            self.store._check_stage_gate("delivery")

    def test_claims_must_resolve_verified_evidence_before_narration(self):
        research = self.root / "research" / "repository.json"
        claims = self.root / "knowledge" / "claims.json"
        research.write_text(json.dumps({"evidence": [{"id": "readme", "verification": "partial", "source_type": "official"}]}), encoding="utf-8")
        claims.write_text(json.dumps({"schema_version": 1, "claims": [{"claim_id": "c1", "statement": "Claim", "evidence_ids": ["readme"], "use_in_narration": True}]}), encoding="utf-8")
        self.assertIn("not verified", validate_claim_archive(research, claims)[0])

    def test_model_analysis_cannot_promote_partial_evidence(self):
        (self.root / "research" / "repository.json").write_text(json.dumps({"full_name": "owner/app", "evidence": [{"id": "readme", "verification": "partial", "source_type": "official", "source_url": "https://example.test"}]}), encoding="utf-8")
        dimensions = {key: 3 for key in ("demand_strength", "pain_prevalence", "novelty", "visual_appeal", "comprehension_ease", "save_value", "share_value", "download_potential", "asset_difficulty")}
        angles = [{"title": f"Angle {n}", "user_pain": "Pain", "user_value": "Value", "hook": "Hook", "evidence_ids": ["readme"], "status": "partial", "scores": dimensions} for n in (1, 2, 3)]
        body = {"schema_version": 1, "software_summary": {"text": "A tool", "evidence_ids": ["readme"], "status": "verified"}, "target_users": [], "pains_and_alternatives": [], "core_features": [], "constraints_and_faq": [], "security_and_license_questions": [], "install_steps": [], "story_angles": angles, "open_questions": []}
        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def read(self): return json.dumps({"choices": [{"message": {"content": json.dumps(body)}}]}).encode()
        with mock.patch.object(analysis_module.urllib.request, "urlopen", return_value=Response()):
            with self.assertRaisesRegex(ValueError, "cannot promote"):
                analysis_module.analyze(self.root, "https://model.example/v1", "model")
        self.assertFalse((self.root / "research" / "analysis.json").exists())
        body["software_summary"]["status"] = "partial"
        with mock.patch.object(analysis_module.urllib.request, "urlopen", return_value=Response()):
            analysis_module.analyze(self.root, "https://model.example/v1", "model")
        claims = json.loads((self.root / "knowledge" / "claims.json").read_text(encoding="utf-8"))["claims"]
        self.assertEqual(claims[0]["analysis_status"], "partial")
        self.assertFalse(claims[0]["use_in_narration"])
        scored = json.loads((self.root / "positioning" / "angles.json").read_text(encoding="utf-8"))["angles"]
        self.assertEqual(len(scored), 3)
        self.assertEqual(sum(bool(angle["selected"]) for angle in scored), 1)
        with mock.patch.object(analysis_module.urllib.request, "urlopen", side_effect=AssertionError("cached analysis should not call the model again")):
            analysis_module.analyze(self.root, "https://model.example/v1", "model")
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM model_runs").fetchone()[0], 1)

    def test_planner_rejects_model_shots_that_cite_unverified_evidence(self):
        (self.root / "research" / "analysis.json").write_text("{}", encoding="utf-8")
        (self.root / "research" / "repository.json").write_text(json.dumps({"full_name": "owner/app", "latest_release": "v1", "evidence": [{"id": "e1", "verification": "partial"}]}), encoding="utf-8")
        (self.root / "positioning" / "angles.json").write_text(json.dumps({"angles": [{"title": "Angle", "selected": True, "evidence_ids": ["e1"]}]}), encoding="utf-8")
        shots = [{"shot_id": f"s{i}", "purpose": "Demo", "feature": "A feature", "user_pain": "Pain", "evidence_ids": ["e1"], "visual_description": "Actual app recording", "capture_method": "screen_recording", "duration_seconds": 6} for i in range(5)]
        angle = {"title": "Angle", "user_pain": "Pain", "user_value": "Value", "hook": "Hook", "evidence_ids": ["e1"], "scores": {}, "selected": True}
        result = {"schema_version": 1, "software_name": "owner/app", "target_duration_seconds": 30, "selected_angle": angle, "storyboard": shots, "narration": "", "publishing_copy": {}, "distribution_page": {}, "requires_human_review": True}
        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def read(self): return json.dumps({"choices": [{"message": {"content": json.dumps(result)}}]}).encode()
        with mock.patch.object(planning_module.urllib.request, "urlopen", return_value=Response()):
            with self.assertRaisesRegex(ValueError, "unverified evidence"):
                planning_module.create_plan(self.root, "https://model.example/v1", "model")
        self.assertFalse((self.root / "storyboard" / "plan.json").exists())

    def test_all_expected_workflow_stages_exist(self):
        self.assertEqual([x["name"] for x in self.store.stage_rows()], STAGES)

    def test_storyboard_creates_idempotent_human_capture_tasks(self):
        plan = {"schema_version": 1, "software_name": "owner/app", "target_duration_seconds": 30,
                "selected_angle": {"title": "Demo", "user_pain": "Pain", "user_value": "Value", "hook": "Hook"},
                "storyboard": [{"shot_id": "phone-shot", "purpose": "Needs physical phone", "feature": "Transfer", "user_pain": "Pairing", "evidence_ids": ["e1"], "visual_description": "Phone and PC together", "capture_method": "multi_device", "duration_seconds": 30, "key_actions": ["Pair", "Send"], "acceptance": ["No private data"]}],
                "narration": "", "publishing_copy": {}, "distribution_page": {}}
        (self.root / "storyboard" / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
        self.store._create_manual_capture_tasks()
        self.store._create_manual_capture_tasks()
        rows = self.store.db.execute("SELECT * FROM human_tasks").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertTrue(json.loads(rows[0]["instructions"])["phone_screen_recording"])

    def test_performance_feedback_accepts_real_nonnegative_metrics(self):
        self.store.db.execute("INSERT INTO performance_feedback(platform,content_id,observed_at,views,saves) VALUES(?,?,?,?,?)", ("xhs", "video-1", "2026-01-01T00:00:00Z", 100, 10))
        self.store.db.commit()
        row = self.store.db.execute("SELECT views,saves FROM performance_feedback").fetchone()
        self.assertEqual(tuple(row), (100, 10))

    def test_feedback_report_uses_latest_snapshot_and_weighted_rates(self):
        self.store.db.executemany("INSERT INTO performance_feedback(platform,content_id,observed_at,views,saves,shares) VALUES(?,?,?,?,?,?)", [("xhs", "a", "2026-01-01T00:00:00Z", 100, 10, 5), ("xhs", "a", "2026-01-02T00:00:00Z", 200, 30, 10), ("xhs", "b", "2026-01-02T00:00:00Z", 100, 10, 10)])
        self.store.db.commit()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(main(["feedback-report", str(self.root)]), 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report["platforms"]["xhs"]["views"], 300)
        self.assertEqual(report["platforms"]["xhs"]["weighted_save_rate"], 0.1333)

    def test_codex_provider_caches_result_and_does_not_repeat_call(self):
        def fake_run(command, **kwargs):
            output_path = Path(command[command.index("-o") + 1])
            output_path.write_text(json.dumps({"ok": True}), encoding="utf-8")
            return __import__("subprocess").CompletedProcess(command, 0, '{"usage":{"input_tokens":4,"output_tokens":2}}\n', "")
        with mock.patch.object(codex_provider.shutil, "which", return_value="codex.exe"), mock.patch.object(codex_provider.subprocess, "run", side_effect=fake_run) as invoke:
            result1, usage1 = codex_provider.run_codex_json(self.root, "test", "Return ok", {"type": "object"})
            result2, usage2 = codex_provider.run_codex_json(self.root, "test", "Return ok", {"type": "object"})
        self.assertEqual(result1, result2)
        self.assertFalse(usage1["cached"])
        self.assertTrue(usage2["cached"])
        self.assertEqual(invoke.call_count, 1)
        row = self.store.db.execute("SELECT input_tokens,output_tokens FROM model_runs").fetchone()
        self.assertEqual(tuple(row), (4, 2))

    def test_package_builder_outputs_links_and_keeps_release_pending(self):
        (self.root / "research" / "repository.json").write_text(json.dumps({"repository_url": "https://github.com/owner/app", "official_links": ["https://example.test/download"], "license_spdx": "MIT", "latest_release": "v1", "evidence": [{"id": "e1", "verification": "verified"}]}), encoding="utf-8")
        (self.root / "storyboard" / "plan.json").write_text(json.dumps({"schema_version": 1, "software_name": "Demo", "target_duration_seconds": 30, "selected_angle": {"title": "Angle", "user_pain": "Pain", "user_value": "Value", "hook": "Hook"}, "storyboard": [{"shot_id": "s1", "purpose": "show", "feature": "f", "user_pain": "p", "evidence_ids": ["e1"], "visual_description": "real app", "capture_method": "screen_recording", "duration_seconds": 30}], "publishing_copy": {"xhs": "Copy [e1]"}, "distribution_page": {"summary": "Summary [e1]"}}), encoding="utf-8")
        for rel in ("renders/final.mp4", "covers/final.jpg", "subtitles/final.srt", "qa/technical.json", "qa/audio.json"):
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"fixture")
        (self.root / "qa" / "technical.json").write_text(json.dumps({"errors": []}), encoding="utf-8")
        (self.root / "qa" / "audio.json").write_text(json.dumps({"comparison": {"requires_listening_and_caption_review": True}}), encoding="utf-8")
        (self.root / "qa" / "subtitle.json").write_text(json.dumps({"captions_sha256": hashlib.sha256((self.root / "subtitles" / "final.srt").read_bytes()).hexdigest(), "speech_report_sha256": hashlib.sha256((self.root / "qa" / "audio.json").read_bytes()).hexdigest(), "errors": [], "decision": "passed_automated_checks"}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Subtitle QA is required"):
            build_delivery_package(self.root, self.root / "storyboard" / "plan.json", "renders/final.mp4", "covers/final.jpg", "subtitles/final.srt", "qa/technical.json", "qa/audio.json")
        path = build_delivery_package(self.root, self.root / "storyboard" / "plan.json", "renders/final.mp4", "covers/final.jpg", "subtitles/final.srt", "qa/technical.json", "qa/audio.json", "qa/subtitle.json")
        result = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(result["manual_release_approval"], "pending")
        self.assertEqual(result["software_page"]["official_download_or_source"], "https://example.test/download")
        self.assertEqual(result["platform_copy"]["xhs"], "Copy")
        self.assertEqual(result["software_page"]["summary"]["summary"], "Summary")
        self.assertEqual(result["speech_qa"], "qa/audio.json")
        self.assertEqual(result["subtitle_qa"], "qa/subtitle.json")
        repository = json.loads((self.root / "research" / "repository.json").read_text(encoding="utf-8"))
        repository["evidence"][0]["verification"] = "partial"
        (self.root / "research" / "repository.json").write_text(json.dumps(repository), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "not verified"):
            build_delivery_package(self.root, self.root / "storyboard" / "plan.json", "renders/final.mp4", "covers/final.jpg", "subtitles/final.srt", "qa/technical.json")

    def test_reopening_stage_invalidates_dependent_checkpoints(self):
        (self.root / "research" / "repository.json").write_text("{}", encoding="utf-8")
        self.store.set_stage("research", "in_progress")
        self.store.set_stage("research", "done")
        self.store.set_stage("knowledge", "in_progress")
        self.store.set_stage("research", "pending", "research refresh")
        self.assertEqual(self.store.stage_status("knowledge"), "pending")


if __name__ == "__main__":
    unittest.main()
