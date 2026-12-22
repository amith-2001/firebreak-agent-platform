"""Tests always run offline. Set before firebreak loads .env, so a developer's live settings never apply."""
import os

os.environ["FIREBREAK_VISION"] = "oracle"
os.environ["FIREBREAK_TRIAGE"] = "rules"
