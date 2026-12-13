"""Provider interfaces; no vendor credentials, API calls, or defaults are assumed."""
from __future__ import annotations

from typing import Protocol


class ResearchAnalyzer(Protocol):
    def analyze(self, repository_evidence: dict) -> dict:
        """Return structured findings and cite evidence IDs for each claim."""


class SpeechSynthesizer(Protocol):
    def synthesize(self, text: str, output_path: str, *, voice: str | None = None) -> dict:
        """Write audio and return provider, voice, and timing metadata."""


class VideoRenderer(Protocol):
    def render(self, storyboard: dict, assets_dir: str, output_path: str) -> dict:
        """Render only the supplied, approved assets and verified storyboard."""


class SoftwareSandbox(Protocol):
    def inspect(self, repository_url: str, version: str, scope: list[str]) -> dict:
        """Run approved tests in an isolated environment and return an auditable report."""

