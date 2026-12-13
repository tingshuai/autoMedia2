from __future__ import annotations

import base64
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from .models import Evidence, RepositoryResearch

API = "https://api.github.com"
SOURCE_SUFFIXES = {".py", ".js", ".ts", ".tsx", ".jsx", ".go", ".rs", ".java", ".cs", ".cpp", ".h", ".php", ".rb", ".swift", ".kt"}


class GitHubError(RuntimeError):
    pass


def parse_repo_url(value: str) -> tuple[str, str, str]:
    parsed = urllib.parse.urlparse(value)
    if parsed.scheme not in {"http", "https"} or parsed.netloc.lower() not in {"github.com", "www.github.com"}:
        raise ValueError("Expected a GitHub repository URL, such as https://github.com/owner/repo")
    parts = [p for p in parsed.path.strip("/").split("/") if p]
    if len(parts) < 2 or parts[0] in {"topics", "orgs", "settings", "login"}:
        raise ValueError("URL must identify /owner/repository")
    return parts[0], parts[1].removesuffix(".git"), f"https://github.com/{parts[0]}/{parts[1].removesuffix('.git')}"


def _get(url: str, accept: str = "application/vnd.github+json"):
    headers = {"Accept": accept, "User-Agent": "ohoo-github-content-workflow/0.1"}
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            body = response.read()
            return json.loads(body) if "json" in response.headers.get("Content-Type", "") else body.decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        message = exc.read().decode("utf-8", "replace")[:500]
        raise GitHubError(f"GitHub API returned HTTP {exc.code} for {url}: {message}") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise GitHubError(f"Could not reach GitHub for {url}: {exc}") from exc


def collect_repository(repository_url: str) -> dict:
    owner, repo, canonical = parse_repo_url(repository_url)
    base = f"{API}/repos/{owner}/{repo}"
    meta = _get(base)
    if not isinstance(meta, dict) or "full_name" not in meta:
        raise GitHubError("GitHub response did not contain repository metadata")
    branch = meta.get("default_branch") or "main"
    tree_data = _get(f"{base}/git/trees/{urllib.parse.quote(branch, safe='')}?recursive=1")
    tree = tree_data.get("tree", []) if isinstance(tree_data, dict) else []
    paths = [entry.get("path", "") for entry in tree if entry.get("type") == "blob"]
    from pathlib import Path
    source_entries = {entry.get("path"): entry for entry in tree if entry.get("type") == "blob"}
    source_files = [p for p in paths if Path(p).suffix.lower() in SOURCE_SUFFIXES][:100]
    readme = None
    readme_text = ""
    try:
        readme = _get(f"{base}/readme")
        readme_text = base64.b64decode(readme.get("content", "")).decode("utf-8", "replace")[:150_000]
    except GitHubError as exc:
        if "HTTP 404" not in str(exc):
            raise
    source_samples = []
    limitations = []
    def source_priority(path: str) -> tuple[int, int, str]:
        lower = path.lower()
        stem = Path(path).stem.lower()
        if any(part in {"test", "tests", "spec", "specs", "fixtures", "vendor", "third_party"} for part in Path(path).parts):
            return (10, lower.count("/"), lower)
        score = 0
        if any(part in {"src", "source", "app", "lib", "core", "engine"} for part in Path(path).parts): score -= 3
        if stem in {"main", "app", "cli", "server", "index", "lib", "core", "engine", "api", "mod"}: score -= 4
        if stem in {"readme", "setup", "config", "constants"}: score += 2
        return (score, lower.count("/"), lower)
    candidates = [p for p in sorted(source_files, key=source_priority) if source_priority(p)[0] < 10][:12]
    pinned_revision = tree_data.get("sha", branch)
    for path in candidates:
        try:
            entry = source_entries[path]
            if entry.get("size", 80_001) > 80_000:
                continue
            encoded_path = "/".join(urllib.parse.quote(part, safe="") for part in path.split("/"))
            raw_url = f"https://raw.githubusercontent.com/{owner}/{repo}/{pinned_revision}/{encoded_path}"
            content = _get(raw_url, accept="text/plain")[:30_000]
            source_samples.append({"path": path, "url": f"{canonical}/blob/{pinned_revision}/{encoded_path}", "content_excerpt": content, "truncated": entry.get("size", 0) > len(content)})
        except (GitHubError, UnicodeDecodeError, KeyError):
            continue
    try:
        releases_raw = _get(f"{base}/releases?per_page=10")
    except GitHubError as exc:
        releases_raw = []
        limitations.append(f"GitHub Releases retrieval failed: {exc}")
    try:
        issues_raw = _get(f"{base}/issues?state=all&per_page=30&sort=updated&direction=desc")
    except GitHubError as exc:
        issues_raw = []
        limitations.append(f"GitHub Issues retrieval failed: {exc}")
    discussions = []
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        query = {"query": "query($owner:String!, $name:String!){repository(owner:$owner,name:$name){discussions(first:20, orderBy:{field:UPDATED_AT,direction:DESC}){nodes{title url body updatedAt category{name}}}}}", "variables": {"owner": owner, "name": repo}}
        req = urllib.request.Request("https://api.github.com/graphql", data=json.dumps(query).encode(), headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json", "User-Agent": "ohoo-github-content-workflow/0.1"})
        try:
            with urllib.request.urlopen(req, timeout=30) as response:
                result = json.loads(response.read())
            nodes = result.get("data", {}).get("repository", {}).get("discussions", {}).get("nodes", [])
            discussions = [{"title": d.get("title"), "url": d.get("url"), "body": (d.get("body") or "")[:3000], "updated_at": d.get("updatedAt"), "category": (d.get("category") or {}).get("name")} for d in nodes]
        except Exception as exc:
            limitations.append(f"GitHub Discussions retrieval failed: {exc}")
    else:
        limitations.append("GitHub Discussions require a configured GITHUB_TOKEN; none was available during collection.")
    releases = [{"tag": r.get("tag_name"), "name": r.get("name"), "published_at": r.get("published_at"), "url": r.get("html_url"), "body": (r.get("body") or "")[:8000]} for r in releases_raw if isinstance(r, dict)]
    issues = [{"number": i.get("number"), "title": i.get("title"), "state": i.get("state"), "updated_at": i.get("updated_at"), "url": i.get("html_url"), "body": (i.get("body") or "")[:3000], "comments": i.get("comments", 0)} for i in issues_raw if isinstance(i, dict) and "pull_request" not in i]
    official_links = []
    if meta.get("homepage"):
        official_links.append(meta["homepage"])
    official_links.extend(dict.fromkeys(re.findall(r"https?://[^\s)\]>\"']+", readme_text)))
    evidence = [
        Evidence(id="repo-metadata", claim="Repository metadata, topics, license declaration, and homepage", source_type="official", source_url=canonical, version=releases[0]["tag"] if releases else None, verification="verified", notes="Collected from GitHub REST API."),
        Evidence(id="repo-readme", claim="README text is primary project documentation; individual claims remain unverified until checked", source_type="official", source_url=f"{canonical}/blob/{branch}/{readme.get('path', 'README.md') if readme else 'README.md'}", version=releases[0]["tag"] if releases else None, verification="partial", notes="README collected; it is not sufficient evidence by itself for product claims."),
        Evidence(id="repo-tree", claim="Repository file tree and candidate source files", source_type="source", source_url=f"{canonical}/tree/{branch}", version=releases[0]["tag"] if releases else None, verification="partial", notes="Paths collected. This stage does not execute code or prove runtime behavior."),
    ]
    return RepositoryResearch(
        repository_url=canonical, full_name=meta["full_name"], description=meta.get("description"), default_branch=branch,
        latest_release=releases[0]["tag"] if releases else None, license_spdx=(meta.get("license") or {}).get("spdx_id"),
        archived=meta.get("archived", False), topics=meta.get("topics", []), readme_path=readme.get("path") if readme else None,
        readme_excerpt=readme_text, tree_paths=paths[:3000], source_files=source_files, source_samples=source_samples, releases=releases, issues=issues, discussions=discussions,
        official_links=official_links[:100], evidence=evidence,
        limitations=limitations + ["Only a small sample of candidate source files is included; they have not been executed or fully reviewed.", "GitHub issue reports and discussions are user feedback and may be inaccurate.", "No installation, runtime, security, or commercial redistribution test was performed."],
    ).model_dump(mode="json")
