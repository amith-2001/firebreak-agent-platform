"""The skill runtime. Production, shadow, eval and replay all run skills through here,
so an eval measures exactly the code path that ships.

The runtime enforces the contract: input/output schemas, the tool allow list,
the timeout, and a safe fallback for any error or invalid output. It records one
decision row per run, carrying the hashes of the contract that produced it.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import importlib
import inspect
import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Optional

from pydantic import ValidationError

from . import contracts, store
from .policy import PermissionDenied, Decision, Principal
from .schemas import SCHEMAS, safe_output

_pool = concurrent.futures.ThreadPoolExecutor(max_workers=8, thread_name_prefix="skill")


class ProviderUnavailable(Exception):
    """The model or a dependency could not be reached; the item should wait, not fail."""


@dataclass
class SkillContext:
    skill: contracts.LoadedSkill
    principal: Principal
    trace_id: str
    kind: str
    task: dict = field(default_factory=dict)  # e.g. a task-scoped token for MCP calls
    input_tokens: int = 0
    output_tokens: int = 0
    cost_basis: str = "none"  # metered | estimated | none
    provider: str = "none"
    model_calls: int = 0
    tool_calls: list = field(default_factory=list)

    @property
    def policy(self) -> dict:
        return self.skill.contract.policy

    def use_tool(self, name: str) -> None:
        """Every tool call goes through here; tools outside the contract are denied and logged."""
        allowed = name in self.skill.contract.permissions.tools
        self.tool_calls.append({"tool": name, "allowed": allowed})
        if not allowed:
            reason = f"tool '{name}' is not in {self.skill.ref}'s allow list"
            with store.tx() as c:
                c.execute("INSERT INTO policy_log(subject,kind,action,resource,allowed,reason,via,created_at) "
                          "VALUES (?,?,?,?,?,?,?,?)",
                          (self.skill.ref, "skill", f"tool:{name}", self.trace_id, 0, reason, "runtime", store.now()))
            raise PermissionDenied(Decision(False, reason))

    def add_usage(self, provider: str, input_tokens: int, output_tokens: int, basis: str) -> None:
        self.provider = provider
        self.model_calls += 1
        self.input_tokens += input_tokens
        self.output_tokens += output_tokens
        if basis == "metered" or self.cost_basis == "none":
            self.cost_basis = basis


@dataclass
class RunResult:
    output: dict
    decision_id: Optional[str]
    trace_id: str
    status: str
    error: Optional[str]
    latency_ms: float
    cost_usd: float
    cost_basis: str
    skill: str
    version: str
    contract_sha: str
    provider: str

    def to_dict(self) -> dict:
        return self.__dict__.copy()


def _call(fn, inputs, ctx):
    if inspect.iscoroutinefunction(fn):
        return asyncio.run(fn(inputs, ctx))
    return fn(inputs, ctx)


def run_skill(name: str, version: str, inputs: dict, *, principal: Principal, kind: str,
              mode: str | None = None, case_id: str | None = None, item_type: str | None = None,
              evidence_id: str | None = None, subject_id: str | None = None, task: dict | None = None,
              record: bool = True) -> RunResult:
    loaded = contracts.load_skill(name, version)
    c = loaded.contract
    in_model = SCHEMAS[c.io.input].model_validate(inputs)  # a bad input is the caller's bug: raise
    mod, _, fn_name = c.entrypoint.partition(":")
    fn = getattr(importlib.import_module(mod), fn_name)
    trace_id = uuid.uuid4().hex[:16]
    ctx = SkillContext(skill=loaded, principal=principal, trace_id=trace_id, kind=kind, task=task or {})

    t0 = time.perf_counter()
    status, error = "ok", None
    try:
        raw = _pool.submit(_call, fn, in_model, ctx).result(timeout=c.timeout_s)
        output = SCHEMAS[c.io.output].model_validate(raw).model_dump()
    except concurrent.futures.TimeoutError:
        status, error = "fallback", f"timeout after {c.timeout_s}s"
        output = safe_output(c.io.output, "provider_unavailable", "The check timed out; it will be retried.", inputs)
    except ProviderUnavailable as e:
        status, error = "fallback", f"provider unavailable: {e}"
        output = safe_output(c.io.output, "provider_unavailable", "The vision model is unavailable; the check will "
                             "resume automatically.", inputs)
    except PermissionDenied as e:
        status, error = "fallback", f"permission denied: {e}"
        output = safe_output(c.io.output, "permission_denied", f"Skill attempted a forbidden action: {e}", inputs)
    except ValidationError as e:
        status, error = "fallback", f"invalid output: {e.errors()[:3]}"
        output = safe_output(c.io.output, "invalid_output", "The skill returned output that failed schema "
                             "validation, so it was referred to a person.", inputs)
    except Exception as e:  # noqa: BLE001 - any skill crash becomes a safe referral
        status, error = "fallback", f"{type(e).__name__}: {e}"
        output = safe_output(c.io.output, "skill_error", "The check failed unexpectedly and was referred.", inputs)
    latency_ms = (time.perf_counter() - t0) * 1000
    cost = contracts.cost_usd(c.model.id, ctx.input_tokens, ctx.output_tokens)

    decision_id = None
    if record:
        decision_id = store.record_decision({
            "trace_id": trace_id, "kind": kind, "skill": name, "skill_version": version, "model": c.model.id,
            "contract_sha": loaded.contract_sha, "prompt_sha": loaded.prompt_sha, "policy_sha": loaded.policy_sha,
            "code_sha": loaded.code_sha, "mode": mode, "case_id": case_id, "item_type": item_type, "evidence_id": evidence_id,
            "subject_id": subject_id, "outcome": output.get("outcome") or output.get("recommended_action"),
            "applied": 0, "status": status, "error": error, "output_json": json.dumps(output),
            "provider": output.get("provider", ctx.provider), "latency_ms": latency_ms, "cost_usd": cost,
            "cost_basis": ctx.cost_basis, "input_tokens": ctx.input_tokens, "output_tokens": ctx.output_tokens,
        })
    return RunResult(output=output, decision_id=decision_id, trace_id=trace_id, status=status, error=error,
                     latency_ms=latency_ms, cost_usd=cost, cost_basis=ctx.cost_basis, skill=name, version=version,
                     contract_sha=loaded.contract_sha, provider=output.get("provider", ctx.provider))
