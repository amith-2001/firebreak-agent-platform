"""Executable skill contracts.

A skill version is a directory `skills/<name>/<version>/` holding `skill.yaml`
and the files it references (prompt). The contract pins everything that can
change behaviour: model ID, effort, prompt (by hash), policy parameters and the
tools the skill may call. Release gates live outside the version, in
`skills/<name>/release_policy.yaml`, so a candidate cannot loosen its own bar.
"""
from __future__ import annotations

import hashlib
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, Optional

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import config
from .schemas import SCHEMAS

# Every tool a skill may be granted, and the scope the caller must hold to use it.
TOOL_CATALOG: dict[str, str] = {
    "vision.detect_vent": "evidence:read",
    "measure.mesh_aperture": "evidence:read",
    "underwriting.get_referral": "referral:read",
    "underwriting.get_evidence": "evidence:read",
    "underwriting.submit_triage": "triage:write",
    "underwriting.decide_referral": "referral:decide",
    "underwriting.list_open_referrals": "referral:list",
}

PINNED_MODELS = {
    # model id -> (input $/MTok, output $/MTok)
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
    "none": (0.0, 0.0),
}

AutonomyMode = Literal["disabled", "shadow", "assist", "supervised", "autonomous"]


class ModelSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: Literal["anthropic", "none"]
    id: str
    effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    max_tokens: int = 4000
    fallbacks: Literal["default", "none"] = "default"

    @field_validator("id")
    @classmethod
    def must_be_pinned(cls, v: str) -> str:
        if "$" in v or "{" in v or v.endswith("latest"):
            raise ValueError(f"model id must be pinned, got {v!r}")
        if v not in PINNED_MODELS:
            raise ValueError(f"unknown model id {v!r}; known: {sorted(PINNED_MODELS)}")
        return v


class IOSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    input: str
    output: str

    @field_validator("input", "output")
    @classmethod
    def schema_exists(cls, v: str) -> str:
        if v not in SCHEMAS:
            raise ValueError(f"unknown schema {v!r}")
        return v


class Permissions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tools: list[str] = Field(default_factory=list)

    @field_validator("tools")
    @classmethod
    def tools_in_catalog(cls, v: list[str]) -> list[str]:
        unknown = [t for t in v if t not in TOOL_CATALOG]
        if unknown:
            raise ValueError(f"tools not in catalog: {unknown}")
        return v


class SkillContract(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    version: str
    owner: str
    description: str
    entrypoint: str  # "module:function"
    io: IOSpec
    model: ModelSpec
    prompt: Optional[str] = None
    policy: dict[str, Any] = Field(default_factory=dict)
    permissions: Permissions = Field(default_factory=Permissions)
    timeout_s: float = 60.0
    eval_dataset: str
    notes: Optional[str] = None

    @field_validator("version")
    @classmethod
    def semver(cls, v: str) -> str:
        if not re.fullmatch(r"\d+\.\d+\.\d+(-[a-z0-9.]+)?", v):
            raise ValueError(f"version must be semver, got {v!r}")
        return v


class ReleasePolicy(BaseModel):
    """Owned by risk/platform, not by the version under test."""
    model_config = ConfigDict(extra="forbid")
    skill: str
    owner: str
    dataset: str
    gates: dict[str, float]
    notes: Optional[str] = None


class LoadedSkill(BaseModel):
    contract: SkillContract
    path: str
    prompt_text: Optional[str] = None
    contract_sha: str
    prompt_sha: Optional[str] = None
    policy_sha: str
    code_sha: str  # the skill's own source: a code change is a new build even if the YAML is unchanged

    @property
    def ref(self) -> str:
        return f"{self.contract.name}@{self.contract.version}"


def canonical(data: bytes) -> bytes:
    """Line endings normalised, so a file hashes the same on Windows and Unix checkouts."""
    return data.replace(b"\r\n", b"\n")


def _sha(data: bytes) -> str:
    return hashlib.sha256(canonical(data)).hexdigest()[:16]


def code_sha(entrypoint: str) -> str:
    """Hash the entrypoint's source. An entrypoint inside a skill subpackage
    (firebreak.skills.vent.skill) hashes the whole subpackage."""
    import importlib.util
    mod = entrypoint.partition(":")[0]
    spec = importlib.util.find_spec(mod)
    if spec is None or not spec.origin:
        return "unknown"
    origin = Path(spec.origin)
    files = [origin]
    if mod.count(".") >= 3:  # firebreak.skills.<pkg>.<module>
        files = sorted(origin.parent.glob("*.py"))
    h = hashlib.sha256()
    for f in files:
        h.update(f.name.encode()); h.update(canonical(f.read_bytes()))
    return h.hexdigest()[:16]


def skill_dir(name: str, version: str) -> Path:
    return config.SKILLS_DIR / name / version


def list_versions(name: str) -> list[str]:
    base = config.SKILLS_DIR / name
    if not base.exists():
        return []
    return sorted(p.name for p in base.iterdir() if (p / "skill.yaml").exists())


def list_skills() -> list[str]:
    return sorted(p.name for p in config.SKILLS_DIR.iterdir() if (p / "release_policy.yaml").exists())


@lru_cache(maxsize=64)
def load_skill(name: str, version: str) -> LoadedSkill:
    d = skill_dir(name, version)
    raw = (d / "skill.yaml").read_bytes()
    contract = SkillContract.model_validate(yaml.safe_load(raw))
    if contract.name != name or contract.version != version:
        raise ValueError(f"{d}: name/version in file ({contract.name}@{contract.version}) "
                         f"do not match directory ({name}@{version})")
    prompt_text = prompt_sha = None
    if contract.prompt:
        pb = (d / contract.prompt).read_bytes()
        prompt_text, prompt_sha = pb.decode("utf-8"), _sha(pb)
    policy_sha = _sha(json.dumps(contract.policy, sort_keys=True).encode())
    return LoadedSkill(contract=contract, path=str(d), prompt_text=prompt_text,
                       contract_sha=_sha(raw), prompt_sha=prompt_sha, policy_sha=policy_sha,
                       code_sha=code_sha(contract.entrypoint))


def load_release_policy(name: str) -> ReleasePolicy:
    p = config.SKILLS_DIR / name / "release_policy.yaml"
    return ReleasePolicy.model_validate(yaml.safe_load(p.read_text()))


def validate(name: str, version: str) -> list[str]:
    """Static checks run by `firebreak validate` and before any promote. Returns problems."""
    problems: list[str] = []
    try:
        load_skill.cache_clear()
        s = load_skill(name, version)
    except Exception as e:  # noqa: BLE001 - report every kind of contract error
        return [f"contract invalid: {e}"]
    c = s.contract
    mod, _, fn = c.entrypoint.partition(":")
    try:
        import importlib
        if not callable(getattr(importlib.import_module(mod), fn, None)):
            problems.append(f"entrypoint {c.entrypoint} is not callable")
    except Exception as e:  # noqa: BLE001
        problems.append(f"entrypoint {c.entrypoint} cannot be imported: {e}")
    if c.model.provider == "anthropic" and not c.prompt:
        problems.append("a model-backed skill must pin a prompt file")
    try:
        rp = load_release_policy(name)
        if rp.dataset != c.eval_dataset:
            problems.append(f"eval_dataset {c.eval_dataset} differs from release policy dataset {rp.dataset}")
    except FileNotFoundError:
        problems.append("no release_policy.yaml for this skill")
    from .evals import dataset as ds
    try:
        ds.verify_lock(c.eval_dataset)
    except Exception as e:  # noqa: BLE001
        problems.append(f"eval dataset: {e}")
    return problems


def cost_usd(model_id: str, input_tokens: int, output_tokens: int) -> float:
    pin, pout = PINNED_MODELS.get(model_id, (0.0, 0.0))
    return round(input_tokens * pin / 1e6 + output_tokens * pout / 1e6, 6)
