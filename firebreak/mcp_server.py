"""Underwriting MCP server (Streamable HTTP, OAuth 2.1 bearer tokens, RFC 8707 audience).

The token says who is calling; services.* decides what they may do, through the same
policy engine as the REST API. An agent's token is bound to one referral and has no
referral:decide scope, so an agent can read and triage but never decide.

Run: python -m firebreak.mcp_server   (http://127.0.0.1:8766/mcp)
"""
from __future__ import annotations

import os
from urllib.parse import urlparse

import jwt
from mcp.server import MCPServer
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken, TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver.exceptions import ToolError

from . import policy, services
from .policy import PermissionDenied


class JWTVerifier(TokenVerifier):
    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            claims = policy.decode(token, policy.MCP_RESOURCE)
        except jwt.PyJWTError:
            return None
        return AccessToken(token=token, client_id=claims["sub"], scopes=claims.get("scope", "").split(),
                           expires_at=claims["exp"], resource=policy.MCP_RESOURCE, subject=claims["sub"],
                           claims=claims)


mcp = MCPServer(
    "firebreak-underwriting",
    instructions="Underwriting referrals for wildfire mitigation checks. Read a referral and its measured evidence, "
                 "then submit a triage summary. Deciding a referral requires an underwriter.",
    token_verifier=JWTVerifier(),
    auth=AuthSettings(issuer_url=policy.ISSUER, resource_server_url=policy.MCP_RESOURCE, required_scopes=[],
                      validate_token_resource=True),
)


def _principal() -> policy.Principal:
    at = get_access_token()
    if at is None or not at.claims:
        raise ToolError("unauthenticated")
    return policy.principal_from_claims(at.claims)


def _call(fn, *args):
    try:
        return fn(_principal(), *args, "mcp")
    except PermissionDenied as e:
        raise ToolError(f"permission_denied: {e}") from e
    except services.NotFound as e:
        raise ToolError(f"not_found: {e}") from e
    except services.Conflict as e:
        raise ToolError(f"conflict: {e}") from e


@mcp.tool()
def get_referral(referral_id: str) -> dict:
    """Get a referral: why the check was sent to a person, the photo region, and any triage so far."""
    return _call(services.get_referral, referral_id)


@mcp.tool()
def get_evidence(referral_id: str) -> dict:
    """Get the measured evidence behind a referral: outcome, reason, opening size with its uncertainty band,
    scale method, quality issues, boxes, and earlier attempts on the same item."""
    return _call(services.get_evidence, referral_id)


@mcp.tool()
def submit_triage(referral_id: str, priority: str, category: str, summary: str, recommended_action: str,
                  evidence_cited: list[str]) -> dict:
    """Record a triage summary for the underwriter. priority: low|medium|high. recommended_action:
    approve|reject|request_retake|inspect_onsite. Cite the evidence fields you relied on."""
    return _call(services.submit_triage, referral_id,
                 {"priority": priority, "category": category, "summary": summary,
                  "recommended_action": recommended_action, "evidence_cited": evidence_cited})


@mcp.tool()
def list_open_referrals() -> list[dict]:
    """List open referrals (underwriters only)."""
    return _call(services.list_referrals, "open")


@mcp.tool()
def decide_referral(referral_id: str, decision: str, note: str, expected_version: int) -> dict:
    """Approve, reject or request a retake on a referral. Requires the referral:decide scope."""
    return _call(services.decide_referral, referral_id, decision, note, expected_version)


def main() -> None:
    import uvicorn
    u = urlparse(policy.MCP_RESOURCE)
    app = mcp.streamable_http_app(host=u.hostname or "127.0.0.1")
    uvicorn.run(app, host=u.hostname or "127.0.0.1", port=u.port or 8766, log_level=os.environ.get("LOG", "warning"))


if __name__ == "__main__":
    main()
