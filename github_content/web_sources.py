from __future__ import annotations

import hashlib
import ipaddress
import json
import socket
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

MAX_BYTES = 2_000_000


def _public_https_url(value: str) -> urllib.parse.ParseResult:
    parsed = urllib.parse.urlparse(value)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("External source URL must be HTTPS with no embedded credentials")
    host = parsed.hostname.lower().rstrip(".")
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        raise ValueError("Local and internal hosts cannot be fetched")
    try:
        addresses = {ipaddress.ip_address(item[4][0]) for item in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)}
    except OSError as exc:
        raise ValueError(f"Could not resolve source host: {exc}") from exc
    if not addresses or any(not address.is_global for address in addresses):
        raise ValueError("Source host must resolve only to public IP addresses")
    return parsed


class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.links: list[str] = []
        self.title_parts: list[str] = []
        self.in_title = False
        self.skip_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "noscript", "svg"}: self.skip_depth += 1
        if tag == "title": self.in_title = True
        if tag == "a":
            href = dict(attrs).get("href")
            if href: self.links.append(href)

    def handle_endtag(self, tag):
        if tag in {"script", "style", "noscript", "svg"} and self.skip_depth: self.skip_depth -= 1
        if tag == "title": self.in_title = False

    def handle_data(self, data):
        text = " ".join(data.split())
        if text and not self.skip_depth: self.parts.append(text)
        if text and self.in_title: self.title_parts.append(text)


def fetch_source(project_dir: Path, source_id: str, url: str, source_type: str) -> Path:
    if source_type not in {"official", "user_feedback", "competitor", "license"}:
        raise ValueError("Unsupported external source type")
    if not source_id or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_" for c in source_id):
        raise ValueError("Source ID may contain only letters, numbers, dash, and underscore")
    project_dir = project_dir.resolve()
    repository_path = project_dir / "research" / "repository.json"
    if not repository_path.is_file():
        raise ValueError("Run GitHub research before adding external source evidence")
    repository = json.loads(repository_path.read_text(encoding="utf-8"))
    evidence = repository.setdefault("evidence", [])
    if any(item.get("id") == source_id for item in evidence):
        raise ValueError(f"Evidence ID already exists: {source_id}")
    parsed = _public_https_url(url)

    class SameHostRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            target = _public_https_url(urllib.parse.urljoin(req.full_url, newurl))
            if target.hostname.lower() != parsed.hostname.lower():
                raise ValueError("Cross-host redirects are not followed")
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    opener = urllib.request.build_opener(SameHostRedirect)
    request = urllib.request.Request(url, headers={"User-Agent": "ohoo-github-content-workflow/0.1", "Accept": "text/html,text/plain;q=0.9"})
    try:
        with opener.open(request, timeout=20) as response:
            content_type = response.headers.get_content_type()
            if content_type not in {"text/html", "text/plain"}:
                raise ValueError(f"Unsupported content type: {content_type}")
            body = response.read(MAX_BYTES + 1)
            if len(body) > MAX_BYTES:
                raise ValueError("External source exceeds 2 MB limit")
            charset = response.headers.get_content_charset() or "utf-8"
    except (urllib.error.URLError, TimeoutError) as exc:
        raise RuntimeError(f"External source fetch failed: {exc}") from exc
    decoded = body.decode(charset, "replace")
    parser = _TextExtractor()
    if content_type == "text/html": parser.feed(decoded)
    else: parser.parts = [decoded]
    text = "\n".join(parser.parts)
    digest = hashlib.sha256(body).hexdigest()
    record = {"id": source_id, "source_type": source_type, "url": url, "fetched_at": datetime.now(timezone.utc).isoformat(), "content_type": content_type, "sha256": digest, "title": " ".join(parser.title_parts), "text": text[:100_000], "truncated": len(text) > 100_000, "links": parser.links[:500], "verification": "partial", "note": "Fetch proves what this page contained at collection time; it does not independently validate factual claims."}
    output = project_dir / "research" / "web" / f"{source_id}.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise ValueError(f"Source artifact already exists: {output.name}")
    evidence.append({"id": source_id, "claim": record["title"] or f"Content from {url}", "source_type": source_type, "source_url": url, "version": None, "acquired_at": record["fetched_at"], "verification": "partial", "notes": f"Fetched text stored at research/web/{source_id}.json; SHA-256 {digest}. Human or model review is required before factual use."})
    output_tmp = output.with_suffix(".json.tmp")
    repository_tmp = repository_path.with_suffix(".json.tmp")
    output_tmp.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    repository_tmp.write_text(json.dumps(repository, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    output_tmp.replace(output)
    repository_tmp.replace(repository_path)
    return output
