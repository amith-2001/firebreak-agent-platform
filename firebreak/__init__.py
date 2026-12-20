"""Firebreak: contracts, permissions, evals and release gates for agent skills."""
from pathlib import Path

from dotenv import load_dotenv

# Settings and keys come from the environment, or from a git-ignored .env at the repo root
# (copy .env.example). A variable already set in the environment wins over .env.
load_dotenv(Path(__file__).resolve().parent.parent / ".env", override=False)
