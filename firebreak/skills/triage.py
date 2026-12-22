"""underwriting_triage: summarise a referral for the underwriter, through MCP only.

The skill holds a task-scoped token (one referral, no decide scope). Tools outside the
contract's allow list are never offered to the model, and the MCP server re-checks the
token on every call, so the boundary holds even if the model asks for more.
Providers: `claude` (tool loop over MCP) or `rules` (deterministic, offline).
"""
from __future__ import annotations

import json

import httpx
from mcp import Client
from mcp.client.oauth import BearerAuth

from .. import config, policy
from ..runtime import ProviderUnavailable, SkillContext
from ..schemas import TriageInput, TriageOutput

SYSTEM = """You triage referrals for underwriters in a wildfire mitigation program. A vent check was referred
to a person. Use get_referral and get_evidence, then call submit_triage exactly once.
Be specific: cite the measured opening and its band against the 1.59-3.18 mm (1/16-1/8 inch) limits,
the scale method, and quality issues. Recommend approve, reject, request_retake or inspect_onsite;
the underwriter decides. Do not invent measurements."""


def _text(result) -> dict:
    if getattr(result, "is_error", False) or getattr(result, "isError", False):
        msg = " ".join(getattr(c, "text", "") for c in result.content)
        raise PermissionError(msg) if "permission_denied" in msg else RuntimeError(msg)
    sc = getattr(result, "structured_content", None) or getattr(result, "structuredContent", None)
    if sc is not None:
        return sc.get("result", sc) if isinstance(sc, dict) and set(sc) == {"result"} else sc
    return json.loads(result.content[0].text)


def _root_cause(e: BaseException) -> BaseException:
    """The MCP client wraps anything raised while it is open in an ExceptionGroup. Unwrap it, so the
    runtime can tell "Claude is unavailable" from a refused call or a crash, and logs the real reason."""
    while isinstance(e, BaseExceptionGroup):
        known = [x for x in e.exceptions if isinstance(x, (ProviderUnavailable, PermissionError))]
        e = (known or e.exceptions)[0]
    return e


def rules_triage(ref: dict, ev: dict) -> dict:
    m = (ev.get("evidence") or {}).get("measurement") or {}
    code = ref["reason_code"]
    lim = (1.5875, 3.175)
    if code == "near_limit" and m:
        lo, hi = m["aperture_low_mm"], m["aperture_high_mm"]
        side = "upper 1/8 inch" if hi > lim[1] else "lower 1/16 inch"
        return dict(priority="medium", category="measurement_at_limit", recommended_action="inspect_onsite",
                    summary=f"Opening {m['aperture_mm']:.2f} mm (band {lo:.2f}-{hi:.2f}) straddles the {side} limit; "
                            f"scale from {m['scale_method']}. A photo cannot settle this; ask for the product "
                            f"label or an on-site check.",
                    evidence_cited=["measurement.aperture_mm", "measurement.aperture_low_mm",
                                    "measurement.aperture_high_mm", "measurement.scale_method"])
    if code == "damaged":
        return dict(priority="high", category="damaged_screen", recommended_action="request_retake",
                    summary="Vision flagged a possible tear in the screen. Ask for a close-up of the damaged area; "
                            "a torn screen fails regardless of mesh size.",
                    evidence_cited=["reason_code"] + (["measurement.aperture_mm"] if m else []))
    if code == "supervised_confirm_verification":
        return dict(priority="low", category="confirm_verification", recommended_action="approve",
                    summary=f"Skill verified the vent: opening {m.get('aperture_mm', 0):.2f} mm, band fully inside "
                            f"the limits. Supervised mode asks a person to confirm before the discount applies.",
                    evidence_cited=["measurement.aperture_low_mm", "measurement.aperture_high_mm"])
    return dict(priority="medium", category=code, recommended_action="inspect_onsite",
                summary=f"Referred with reason '{code}': {ref['reason']}", evidence_cited=["reason_code"])


async def _claude(client: Client, inputs: TriageInput, ctx: SkillContext, allowed: set[str]) -> None:
    import anthropic
    from anthropic import AsyncAnthropic
    from anthropic.lib.tools.mcp import async_mcp_tool

    listed = (await client.list_tools()).tools
    tools = [async_mcp_tool(t, client.session) for t in listed if f"underwriting.{t.name}" in allowed]
    spec = ctx.skill.contract.model
    # Server-side fallback: if the model declines, the API retries on a fallback model.
    fallback = (dict(betas=["server-side-fallback-2026-07-01"], fallbacks="default")
                if spec.fallbacks == "default" else {})
    try:
        runner = AsyncAnthropic(max_retries=2).beta.messages.tool_runner(
            model=spec.id, max_tokens=spec.max_tokens, system=ctx.skill.prompt_text or SYSTEM, tools=tools,
            max_iterations=6, **fallback,
            output_config={"effort": spec.effort},
            messages=[{"role": "user", "content": f"Triage referral {inputs.referral_id}."}])
        async for msg in runner:
            ctx.add_usage(msg.model, msg.usage.input_tokens, msg.usage.output_tokens, "metered")
    except (anthropic.APIConnectionError, anthropic.RateLimitError, anthropic.InternalServerError,
            anthropic.AuthenticationError) as e:
        raise ProviderUnavailable(str(e)) from e
    except TypeError as e:
        if config.is_missing_credentials(e):
            raise ProviderUnavailable(config.NO_CREDENTIALS) from e
        raise


async def _subscription(inputs: TriageInput, ctx: SkillContext, allowed: set[str], token: str) -> None:
    """The same agent, run by the local Claude Code under its owner's login. It gets the same
    task-scoped token and only the contract's tools; the MCP server still checks every call."""
    import asyncio
    from .. import claude_code
    spec = ctx.skill.contract.model
    r = await asyncio.to_thread(
        claude_code.ask, f"Triage referral {inputs.referral_id}.", model=spec.id, effort=spec.effort,
        system=ctx.skill.prompt_text or SYSTEM,
        mcp={"underwriting": {"type": "http", "url": policy.MCP_RESOURCE,
                              "headers": {"Authorization": "Bearer ${FIREBREAK_AGENT_TOKEN}"}}},
        allowed_tools=[f"mcp__underwriting__{t.split('.', 1)[1]}" for t in sorted(allowed)],
        env={"FIREBREAK_AGENT_TOKEN": token})  # by environment, so it never shows in the process list
    ctx.add_usage(r.model, r.input_tokens, r.output_tokens, "plan")


async def run(inputs: TriageInput, ctx: SkillContext) -> dict:
    token = ctx.task.get("token")
    if not token:
        raise PermissionError("triage needs a task-scoped token")
    allowed = set(ctx.skill.contract.permissions.tools)
    try:
        async with Client(policy.MCP_RESOURCE, auth=BearerAuth(token)) as client:
            async def call(tool: str, args: dict) -> dict:
                ctx.use_tool(f"underwriting.{tool}")
                return _text(await client.call_tool(tool, args))

            mode = config.triage_mode()
            if mode in ("claude", "subscription"):
                if mode == "claude":
                    await _claude(client, inputs, ctx, allowed)
                else:
                    await _subscription(inputs, ctx, allowed, token)
                ref = await call("get_referral", {"referral_id": inputs.referral_id})
                if not ref.get("triage"):
                    raise ValueError("model finished without submitting triage")
                t = ref["triage"]
                provider = mode
            else:
                ref = await call("get_referral", {"referral_id": inputs.referral_id})
                ev = await call("get_evidence", {"referral_id": inputs.referral_id})
                t = rules_triage(ref, ev)
                await call("submit_triage", {"referral_id": inputs.referral_id, **t})
                ctx.add_usage("rules", 0, 0, "none")
                provider = "rules"
    except (OSError, ExceptionGroup) as e:
        cause = _root_cause(e)
        if isinstance(cause, (OSError, httpx.TransportError)) and not isinstance(cause, PermissionError):
            raise ProviderUnavailable(f"MCP server unreachable at {policy.MCP_RESOURCE}") from e
        raise cause
    return TriageOutput(referral_id=inputs.referral_id, priority=t["priority"], category=t["category"],
                        summary=t["summary"], recommended_action=t["recommended_action"],
                        evidence_cited=t.get("evidence_cited", []), provider=provider).model_dump()
