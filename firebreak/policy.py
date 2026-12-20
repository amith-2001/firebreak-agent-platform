"""One policy engine for every entry point: REST, MCP tools and the skill runtime.

Default deny. A principal is allowed an action only if a scope grants it AND the
resource sits inside the principal's case (and, for agents, referral) boundary.
Every denial and every write is logged to `policy_log`.
"""
from __future__ import annotations

import os
import secrets
import time
from dataclasses import dataclass, field
from typing import Literal, Optional

import jwt

from . import config, store

ISSUER = "http://127.0.0.1:8765"
API_AUD = "http://127.0.0.1:8765/api"
MCP_RESOURCE = os.environ.get("FIREBREAK_MCP_URL", "http://127.0.0.1:8766/mcp")

Kind = Literal["homeowner", "underwriter", "agent", "operator", "system"]

ROLE_SCOPES: dict[str, list[str]] = {
    "homeowner": ["case:read", "evidence:write"],
    "underwriter": ["case:read", "evidence:read", "referral:read", "referral:list", "referral:decide", "audit:read"],
    # Task-scoped: bound to one referral, cannot decide it.
    "agent": ["referral:read", "evidence:read", "triage:write"],
    # Runs releases and autonomy modes; cannot decide referrals (separation of duties).
    "operator": ["case:read", "evidence:read", "referral:list", "audit:read", "skill:manage"],
    "system": ["case:read", "evidence:read", "evidence:write", "referral:read", "referral:list",
               "decision:write", "skill:invoke"],
}

READ_ACTIONS = {"case:read", "evidence:read", "referral:read", "referral:list", "audit:read"}


@dataclass(frozen=True)
class Principal:
    subject: str
    kind: Kind
    scopes: frozenset[str]
    cases: frozenset[str] = frozenset()        # {"*"} = all cases
    referrals: Optional[frozenset[str]] = None  # agents only: the referrals of their task
    skill: Optional[str] = None                 # agents only: the skill acting

    @property
    def label(self) -> str:
        return f"{self.kind}:{self.subject}"


@dataclass(frozen=True)
class Resource:
    type: str
    id: str
    case_id: Optional[str] = None
    referral_id: Optional[str] = None

    def __str__(self) -> str:
        return f"{self.type}/{self.id}"


@dataclass
class Decision:
    allowed: bool
    reason: str
    extra: dict = field(default_factory=dict)


class PermissionDenied(Exception):
    def __init__(self, decision: Decision):
        super().__init__(decision.reason)
        self.decision = decision


SYSTEM = Principal("workflow", "system", frozenset(ROLE_SCOPES["system"]), frozenset({"*"}))


def authorize(p: Principal, action: str, res: Resource, via: str) -> Decision:
    if action not in p.scopes:
        d = Decision(False, f"scope '{action}' not granted to {p.kind}")
    elif res.case_id is not None and "*" not in p.cases and res.case_id not in p.cases:
        d = Decision(False, f"{p.label} is not bound to case {res.case_id}")
    elif p.referrals is not None and res.referral_id is not None and res.referral_id not in p.referrals:
        d = Decision(False, f"{p.label} is bound to referrals {sorted(p.referrals)}, not {res.referral_id}")
    elif p.referrals is not None and res.type == "referral_list":
        d = Decision(False, "task-scoped agents cannot list referrals")
    else:
        d = Decision(True, "allowed")
    if not d.allowed or action not in READ_ACTIONS:
        with store.tx() as c:
            c.execute("INSERT INTO policy_log(subject,kind,action,resource,allowed,reason,via,created_at) "
                      "VALUES (?,?,?,?,?,?,?,?)",
                      (p.subject, p.kind, action, str(res), int(d.allowed), d.reason, via, store.now()))
    return d


def require(p: Principal, action: str, res: Resource, via: str) -> None:
    d = authorize(p, action, res, via)
    if not d.allowed:
        raise PermissionDenied(d)


# ---- tokens -------------------------------------------------------------------------------

def _secret() -> str:
    path = config.VAR_DIR / "jwt_secret"
    if not path.exists():
        path.write_text(secrets.token_hex(32))
    return path.read_text().strip()


def issue_token(kind: Kind, subject: str, *, cases: list[str], referrals: list[str] | None = None,
                skill: str | None = None, ttl_s: int = 3600, scopes: list[str] | None = None) -> str:
    now = int(time.time())
    claims = {
        "iss": ISSUER, "sub": subject, "kind": kind, "iat": now, "exp": now + ttl_s,
        "aud": [API_AUD, MCP_RESOURCE] if kind != "agent" else [MCP_RESOURCE],
        "scope": " ".join(scopes if scopes is not None else ROLE_SCOPES[kind]),
        "cases": cases,
    }
    if referrals is not None:
        claims["referrals"] = referrals
    if skill:
        claims["skill"] = skill
    return jwt.encode(claims, _secret(), algorithm="HS256")


def decode(token: str, audience: str) -> dict:
    return jwt.decode(token, _secret(), algorithms=["HS256"], audience=audience, issuer=ISSUER)


def principal_from_claims(claims: dict) -> Principal:
    refs = claims.get("referrals")
    return Principal(
        subject=claims["sub"], kind=claims["kind"], scopes=frozenset(claims.get("scope", "").split()),
        cases=frozenset(claims.get("cases", [])),
        referrals=frozenset(refs) if refs is not None else None, skill=claims.get("skill"),
    )


# ---- autonomy -----------------------------------------------------------------------------

def autonomy_effect(mode: str, outcome: str) -> tuple[str, bool, str | None]:
    """What happens to a skill outcome under an autonomy mode.

    Returns (state_to_apply, send_to_queue, queue_reason). Under shadow and assist the
    skill never changes the item; a human decides. Under supervised the skill applies
    outcomes that ask the homeowner for something (retake, fix) or refer, but a
    verification, which changes the premium, waits for an underwriter.
    """
    if mode == "disabled":
        return "referred", True, "skill_disabled"
    if mode in ("shadow", "assist"):
        return "referred", True, f"{mode}_mode"
    if mode == "supervised":
        if outcome == "verified":
            return "referred", True, "supervised_confirm_verification"
        return outcome, outcome == "referred", None
    if mode == "autonomous":
        return outcome, outcome == "referred", None
    raise ValueError(mode)
