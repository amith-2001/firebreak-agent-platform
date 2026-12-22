"""Paths and settings shared across the platform."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = ROOT / "skills"
DATA_DIR = ROOT / "data"
DATASETS_DIR = DATA_DIR / "datasets"
RUNS_DIR = ROOT / "runs"
VAR_DIR = Path(os.environ.get("FIREBREAK_VAR", ROOT / "var"))
EVIDENCE_DIR = VAR_DIR / "evidence"
CACHE_PATH = VAR_DIR / "vision_cache.jsonl"


def db_path() -> Path:
    return Path(os.environ.get("FIREBREAK_DB", VAR_DIR / "firebreak.db"))


NO_CREDENTIALS = ("No Claude API credentials found. Put ANTHROPIC_API_KEY in .env (copy .env.example) "
                  "or run `ant auth login`, then restart. Checks wait as 'verification_pending' and resume.")


def is_missing_credentials(e: Exception) -> bool:
    """The SDK raises TypeError before sending anything when it finds no key, token or profile."""
    return isinstance(e, TypeError) and "authentication method" in str(e)


def claude_key_in_env() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))


def vision_mode() -> str:
    """Which vision provider skills use: oracle | cached | claude (API key) | subscription (local Claude Code)."""
    return os.environ.get("FIREBREAK_VISION", "oracle")


def triage_mode() -> str:
    """Which provider the triage skill uses: rules | claude (API key) | subscription (local Claude Code)."""
    return os.environ.get("FIREBREAK_TRIAGE", "rules")


for _d in (VAR_DIR, EVIDENCE_DIR, RUNS_DIR):
    _d.mkdir(parents=True, exist_ok=True)
