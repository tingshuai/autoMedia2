from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse


def _safe_file(root: Path, relative: str) -> Path:
    path = (root / relative).resolve()
    if root not in path.parents or not path.is_file():
        raise ValueError(f"Expected an existing project file: {relative}")
    return path


def _origin(url: str) -> tuple[str, str, int | None]:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Browser targets must be public HTTP(S) URLs without embedded credentials")
    return parsed.scheme, parsed.hostname.lower().rstrip("."), parsed.port


def _safe_url(url: str) -> str:
    parsed = urlparse(url)
    return parsed._replace(query="[redacted]" if parsed.query else "", fragment="").geturl()


def _check_safety_review(root: Path) -> tuple[dict, set[str]]:
    review_path = root / "safety" / "review.json"
    if not review_path.is_file():
        raise ValueError("Remote browser automation requires an approved safety/review.json")
    review = json.loads(review_path.read_text(encoding="utf-8"))
    if (review.get("decision") != "approved" or review.get("scope_authorized") is not True
            or review.get("sensitive_access_blocked") is not True or review.get("shared_folders") != []
            or review.get("clipboard_sharing") is not False or review.get("snapshot_restore") is not True
            or not review.get("resource_limits")):
        raise ValueError("Browser safety review must approve scope, sensitive-resource blocking, no shared folders/clipboard, snapshot recovery, and resource limits")
    allowed = review.get("network_policy", {}).get("allowed_hosts")
    policy = review.get("network_policy", {})
    if (policy.get("egress") != "deny-by-default"
            or policy.get("enforcement") not in {"vm-firewall", "vlan-firewall", "isolated-vswitch"}
            or not isinstance(allowed, list) or not allowed
            or any(not isinstance(host, str) or not host.strip() or "*" in host for host in allowed)):
        raise ValueError("Browser safety review must define deny-by-default VM/VLAN egress enforcement and an explicit non-wildcard allowed_hosts list")
    return review, {host.lower().rstrip(".") for host in allowed}


def explore_web(project_dir: Path, actions_file: str, output_dir: str,
                endpoint_env: str = "GITHUB_CONTENT_PLAYWRIGHT_WS") -> dict:
    """Run a finite declarative browser session against a separately isolated remote Playwright runtime."""
    root = project_dir.resolve()
    actions_path = _safe_file(root, actions_file)
    review, allowed_hosts = _check_safety_review(root)
    endpoint = os.environ.get(endpoint_env, "").strip()
    if not endpoint:
        raise ValueError(f"Set {endpoint_env} to the approved remote Playwright WebSocket endpoint")
    parsed_endpoint = urlparse(endpoint)
    if parsed_endpoint.scheme not in {"wss", "ws"} or not parsed_endpoint.netloc:
        raise ValueError("Playwright endpoint must be a ws:// or wss:// WebSocket URL")
    endpoint_host = (parsed_endpoint.hostname or "").lower()
    if parsed_endpoint.scheme == "ws" and endpoint_host not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("Non-local Playwright endpoints must use encrypted wss:// transport")
    actions = json.loads(actions_path.read_text(encoding="utf-8"))
    if not isinstance(actions, list) or not actions or len(actions) > 100:
        raise ValueError("Action file must contain 1..100 declarative browser actions")
    for index, action in enumerate(actions, 1):
        if not isinstance(action, dict) or action.get("type") not in {"goto", "click", "fill", "press", "wait", "screenshot"}:
            raise ValueError(f"Action {index} has an unsupported action type")
        if action["type"] == "goto":
            _, host, _ = _origin(action.get("url", ""))
            if host not in allowed_hosts:
                raise ValueError(f"Action {index} target host is not allowlisted by the approved safety review: {host}")
        if action["type"] in {"click", "fill", "press"} and not isinstance(action.get("selector"), str):
            raise ValueError(f"Action {index} requires a selector string")
        if action["type"] == "fill" and not isinstance(action.get("value"), str):
            raise ValueError(f"Action {index} requires a text value")
        if action["type"] == "fill" and action.get("data_classification") != "synthetic":
            raise ValueError(f"Action {index} fill requires data_classification=synthetic")
        if action["type"] in {"fill", "click", "press"} and any(token in action.get("selector", "").lower() for token in ("password", "passwd", "secret", "token", "api-key", "apikey")):
            raise ValueError(f"Action {index} may not target a credential-like field")
        if action["type"] == "wait" and (not isinstance(action.get("milliseconds"), int) or not 0 <= action["milliseconds"] <= 10000):
            raise ValueError(f"Action {index} wait must be between 0 and 10000 milliseconds")

    destination = (root / output_dir).resolve()
    if root not in destination.parents:
        raise ValueError("Browser output must stay inside the project")
    screenshots_dir = destination / "screenshots"
    screenshots_dir.mkdir(parents=True, exist_ok=True)
    log = []
    blocked_requests = []
    started = time.monotonic()

    async def run() -> list[dict]:
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise RuntimeError("Install the optional Playwright client in the configured D:\\CodexData\\CodexDownloads environment") from exc
        async with async_playwright() as playwright:
            browser = await playwright.chromium.connect(endpoint, timeout=15000)
            context = await browser.new_context(accept_downloads=False, ignore_https_errors=False,
                                                service_workers="block")
            page = await context.new_page()
            page.set_default_timeout(10000)
            async def enforce_network(route):
                request_url = route.request.url
                if urlparse(request_url).scheme in {"about", "data", "blob"}:
                    await route.continue_()
                    return
                try:
                    _, request_host, _ = _origin(request_url)
                except ValueError:
                    request_host = ""
                if request_host not in allowed_hosts:
                    blocked_requests.append({"url": _safe_url(request_url), "reason": "host is not allowlisted"})
                    await route.abort("blockedbyclient")
                    return
                await route.continue_()
            await page.route("**/*", enforce_network)
            try:
                for index, action in enumerate(actions, 1):
                    kind = action["type"]
                    record = {"index": index, "type": kind, "started_at": datetime.now(timezone.utc).isoformat(), "url_before": _safe_url(page.url)}
                    try:
                        if kind == "goto":
                            await page.goto(action["url"], wait_until="domcontentloaded", timeout=30000)
                        elif kind == "click":
                            locator = page.locator(action["selector"])
                            box = await locator.first.bounding_box()
                            await locator.first.click()
                            record["bounds"] = box
                        elif kind == "fill":
                            await page.locator(action["selector"]).first.fill(action["value"])
                        elif kind == "press":
                            await page.locator(action["selector"]).first.press(action.get("key", "Enter"))
                        elif kind == "wait":
                            await page.wait_for_timeout(action["milliseconds"])
                        elif kind == "screenshot":
                            path = screenshots_dir / f"step-{index:03}.png"
                            await page.screenshot(path=str(path), full_page=False, animations="disabled")
                            record["screenshot"] = path.relative_to(root).as_posix()
                        record["url_after"] = _safe_url(page.url)
                        record["result"] = "completed"
                    except Exception as exc:
                        record["result"] = "failed"
                        record["error"] = str(exc)[:1000]
                        record["url_after"] = _safe_url(page.url)
                        log.append(record)
                        break
                    log.append(record)
            finally:
                await context.close()
                await browser.close()
        return log

    session_error = None
    try:
        asyncio.run(run())
    except Exception as exc:
        session_error = f"{type(exc).__name__}: {re.sub(r'wss?://[^\\s]+', '[endpoint]', str(exc))[:1000]}"
    for item in log:
        if item.get("screenshot"):
            screenshot_path = root / item["screenshot"]
            item["screenshot_sha256"] = hashlib.sha256(screenshot_path.read_bytes()).hexdigest()
            item["screenshot_bytes"] = screenshot_path.stat().st_size
    report = {
        "schema_version": 1,
        "mode": "exploration",
        "recording_is_formal_material": False,
        "project": str(root),
        "actions_file": actions_path.relative_to(root).as_posix(),
        "actions_sha256": hashlib.sha256(actions_path.read_bytes()).hexdigest(),
        "safety_review_sha256": hashlib.sha256((root / "safety" / "review.json").read_bytes()).hexdigest(),
        "sandbox_profile": review["sandbox_profile"],
        "endpoint_env": endpoint_env,
        "action_log": log,
        "blocked_requests": blocked_requests,
        "session_error": session_error,
        "failed": session_error is not None or any(item.get("result") == "failed" for item in log),
        "duration_ms": round((time.monotonic() - started) * 1000),
        "screenshots_dir": screenshots_dir.relative_to(root).as_posix(),
        "recording_is_available": False,
        "note": "Exploration screenshots are review aids, not formal footage. Use the approved isolated desktop capture route for recording.",
        "human_review_required": True,
    }
    report_path = destination / "exploration-report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report
