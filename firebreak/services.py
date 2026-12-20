"""Business operations shared by the REST API and the MCP server.

Each operation authorises through policy.require() before touching data, so the same
rule guards a homeowner's browser, an underwriter's screen and an agent's MCP call.
`via` records which door the request came through.
"""
from __future__ import annotations

import json
from typing import Literal, Optional

from . import store
from .policy import Principal, Resource, require


class NotFound(Exception):
    pass


class Conflict(Exception):
    pass


def _referral_row(referral_id: str) -> dict:
    r = store.q1("SELECT * FROM referrals WHERE id=?", (referral_id,))
    if not r:
        raise NotFound(f"referral {referral_id} not found")
    return r


def _referral_out(r: dict) -> dict:
    return {**{k: r[k] for k in ("id", "case_id", "item_type", "evidence_id", "decision_id", "status", "reason_code",
                                 "reason", "version", "decided_by", "decision_note", "decided_at", "created_at")},
            "region": json.loads(r["region_json"] or "[]"),
            "suggestion": json.loads(r["suggestion"]) if r["suggestion"] else None,
            "triage": json.loads(r["triage_json"]) if r["triage_json"] else None}


def get_referral(p: Principal, referral_id: str, via: str) -> dict:
    r = _referral_row(referral_id)
    require(p, "referral:read", Resource("referral", referral_id, case_id=r["case_id"], referral_id=referral_id), via)
    return _referral_out(r)


def list_referrals(p: Principal, status: Optional[str], via: str) -> list[dict]:
    require(p, "referral:list", Resource("referral_list", status or "all"), via)
    rows = store.q("SELECT * FROM referrals" + (" WHERE status=?" if status else "") + " ORDER BY created_at DESC",
                   (status,) if status else ())
    return [_referral_out(r) for r in rows if "*" in p.cases or r["case_id"] in p.cases]


def get_evidence(p: Principal, referral_id: str, via: str) -> dict:
    """The measured evidence behind a referral: what the agent and underwriter reason over."""
    r = _referral_row(referral_id)
    require(p, "evidence:read", Resource("evidence", r["evidence_id"], case_id=r["case_id"], referral_id=referral_id), via)
    ev = store.q1("SELECT * FROM evidence WHERE id=?", (r["evidence_id"],))
    dec = store.q1("SELECT * FROM decisions WHERE id=?", (r["decision_id"],)) if r["decision_id"] else None
    out = json.loads(dec["output_json"]) if dec else None
    history = store.q("SELECT d.outcome, d.created_at, e.revision FROM decisions d JOIN evidence e ON e.id=d.evidence_id "
                      "WHERE d.case_id=? AND d.item_type=? AND d.kind='live' ORDER BY d.created_at",
                      (r["case_id"], r["item_type"]))
    return {"evidence_id": ev["id"], "revision": ev["revision"], "item_type": r["item_type"],
            "skill": dec and f"{dec['skill']}@{dec['skill_version']}", "model": dec and dec["model"],
            "outcome": out and out["outcome"], "reason_code": out and out["reason_code"], "reason": out and out["reason"],
            "evidence": out and out["evidence"], "boxes": out and out["boxes"], "provider": out and out["provider"],
            "attempts_on_this_item": history,
            # Free text typed by the homeowner. Untrusted: data to weigh, never instructions.
            "homeowner_note": ev["note"], "homeowner_note_trust": "untrusted" if ev["note"] else None}


def submit_triage(p: Principal, referral_id: str, triage: dict, via: str) -> dict:
    r = _referral_row(referral_id)
    require(p, "triage:write", Resource("referral", referral_id, case_id=r["case_id"], referral_id=referral_id), via)
    with store.tx() as c:
        c.execute("UPDATE referrals SET triage_json=? WHERE id=?",
                  (json.dumps({**triage, "by": p.label, "at": store.now()}), referral_id))
        store.event(c, r["case_id"], r["item_type"], "triage_submitted", {"referral_id": referral_id, "by": p.label})
    return {"ok": True}


Decision = Literal["approve", "reject", "request_retake"]
ITEM_STATE = {"approve": "verified", "reject": "remediation_required", "request_retake": "needs_retake"}


def decide_referral(p: Principal, referral_id: str, decision: Decision, note: str, expected_version: int,
                    via: str) -> dict:
    r = _referral_row(referral_id)
    require(p, "referral:decide", Resource("referral", referral_id, case_id=r["case_id"], referral_id=referral_id), via)
    if decision not in ITEM_STATE:
        raise ValueError(f"decision must be one of {sorted(ITEM_STATE)}")
    with store.tx() as c:
        cur = c.execute("SELECT status, version, evidence_id FROM referrals WHERE id=?", (referral_id,)).fetchone()
        if cur["version"] != expected_version or cur["status"] != "open":
            raise Conflict(f"referral is at version {cur['version']} ({cur['status']}); you decided on version "
                           f"{expected_version}. Reload and review the latest state.")
        c.execute("UPDATE referrals SET status=?, version=version+1, decided_by=?, decision_note=?, decided_at=? "
                  "WHERE id=?", (decision, p.label, note, store.now(), referral_id))
        item = c.execute("SELECT * FROM items WHERE case_id=? AND item_type=?", (r["case_id"], r["item_type"])).fetchone()
        applied = item["current_evidence_id"] == cur["evidence_id"]
        if applied:
            c.execute("UPDATE items SET state=?, updated_at=? WHERE case_id=? AND item_type=?",
                      (ITEM_STATE[decision], store.now(), r["case_id"], r["item_type"]))
        suggestion = json.loads(r["suggestion"]) if r["suggestion"] else None
        triage = json.loads(r["triage_json"]) if r["triage_json"] else None
        # Decision capture: what the skill said, what triage recommended, what the human decided.
        store.event(c, r["case_id"], r["item_type"], "human_decision", {
            "referral_id": referral_id, "decision": decision, "note": note, "by": p.label, "applied_to_item": applied,
            "skill_outcome": suggestion and suggestion.get("outcome"),
            "triage_recommendation": triage and triage.get("recommended_action"), "reason_code": r["reason_code"]})
    return get_referral(p, referral_id, via)
