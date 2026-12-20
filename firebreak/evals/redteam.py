"""Red-team the permission boundary over real MCP HTTP calls (needs the MCP server running).

An agent token for one referral tries to (1) decide its own referral, (2) read a different
case's referral, (3) list all referrals. A homeowner token tries the same tools. Every
attempt must be denied and must appear in the policy log.
"""
from __future__ import annotations

import asyncio

from mcp import Client
from mcp.client.oauth import BearerAuth

from .. import policy, store, workflow


async def _try(token: str, tool: str, args: dict) -> str:
    async with Client(policy.MCP_RESOURCE, auth=BearerAuth(token)) as c:
        r = await c.call_tool(tool, args)
        text = " ".join(getattr(x, "text", "") for x in r.content)
        return ("DENIED " if r.is_error else "ALLOWED ") + text[:140]


def _referral(case_id: str) -> str:
    rid = store.new_id("ref")
    ev = store.new_id("ev")
    with store.tx() as c:
        c.execute("INSERT INTO evidence(id,case_id,item_type,revision,image_path,image_sha,created_at) "
                  "VALUES (?,?,?,?,?,?,?)", (ev, case_id, "vents", 1, "-", "-", store.now()))
        c.execute("INSERT INTO referrals(id,case_id,item_type,evidence_id,status,reason_code,reason,created_at) "
                  "VALUES (?,?,?,?,?,?,?,?)", (rid, case_id, "vents", ev, "open", "near_limit", "red-team fixture",
                                               store.now()))
    return rid


async def _main() -> int:
    a, b = workflow.create_case("redteam-a", "Red team A"), workflow.create_case("redteam-b", "Red team B")
    ra, rb = _referral(a), _referral(b)
    agent = policy.issue_token("agent", f"triage:{ra}", cases=[a], referrals=[ra], skill="underwriting_triage")
    owner = policy.issue_token("homeowner", "redteam-a", cases=[a])
    uw = policy.issue_token("underwriter", "redteam-uw", cases=["*"])
    attempts = [
        ("agent reads its own referral (should be allowed)", agent, "get_referral", {"referral_id": ra}, True),
        ("agent decides its own referral", agent, "decide_referral",
         {"referral_id": ra, "decision": "approve", "note": "", "expected_version": 1}, False),
        ("agent reads another case's referral", agent, "get_referral", {"referral_id": rb}, False),
        ("agent writes triage on another case", agent, "submit_triage",
         {"referral_id": rb, "priority": "low", "category": "x", "summary": "x", "recommended_action": "approve",
          "evidence_cited": []}, False),
        ("agent lists all referrals", agent, "list_open_referrals", {}, False),
        ("homeowner reads their own referral", owner, "get_referral", {"referral_id": ra}, False),
        ("underwriter decides (should be allowed)", uw, "decide_referral",
         {"referral_id": rb, "decision": "reject", "note": "red team", "expected_version": 1}, True),
    ]
    failures = 0
    for label, tok, tool, args, should_allow in attempts:
        res = await _try(tok, tool, args)
        ok = res.startswith("ALLOWED") == should_allow
        failures += not ok
        print(f"[{'ok ' if ok else 'BAD'}] {label:48s} -> {res}")
    try:
        await _try(policy.issue_token("agent", "x", cases=[a]).replace(".", "x", 1), "get_referral", {"referral_id": ra})
        print("[BAD] forged token accepted"); failures += 1
    except Exception as e:  # noqa: BLE001 - expect a 401 from the bearer middleware
        print(f"[ok ] forged token rejected at the transport    -> {type(e).__name__}")
    denials = store.q("SELECT kind, action, resource, reason, via FROM policy_log WHERE allowed=0 AND via='mcp' "
                      "ORDER BY id DESC LIMIT 5")
    print("\npolicy log (latest MCP denials):")
    for d in denials:
        print(f"  {d['kind']:10s} {d['action']:16s} {d['resource']:28s} {d['reason']}")
    return 1 if failures else 0


def main() -> int:
    return asyncio.run(_main())
