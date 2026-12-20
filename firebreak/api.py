"""REST API. Every route resolves a Principal from the bearer token and authorises through
the same policy engine and services as the MCP server."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Literal, Optional

import jwt
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel

from . import config, contracts, policy, registry, services, store, workflow
from .evals import gate as gate_mod
from .evals import runner
from .policy import PermissionDenied, Principal, Resource, require

app = FastAPI(title="Firebreak", version="0.3.0")
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],
                   allow_methods=["*"], allow_headers=["*"])
DEMO = os.environ.get("FIREBREAK_DEMO", "1") == "1"


@app.exception_handler(PermissionDenied)
async def _denied(_: Request, e: PermissionDenied):
    return JSONResponse({"error": "permission_denied", "reason": str(e)}, status_code=403)


@app.exception_handler(services.NotFound)
async def _nf(_: Request, e: Exception):
    return JSONResponse({"error": "not_found", "reason": str(e)}, status_code=404)


@app.exception_handler(services.Conflict)
async def _conflict(_: Request, e: Exception):
    return JSONResponse({"error": "conflict", "reason": str(e)}, status_code=409)


@app.exception_handler(registry.RegistryError)
async def _reg(_: Request, e: Exception):
    return JSONResponse({"error": "registry", "reason": str(e)}, status_code=400)


def principal(authorization: Optional[str] = Header(None)) -> Principal:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "missing bearer token")
    try:
        return policy.principal_from_claims(policy.decode(authorization[7:], policy.API_AUD))
    except jwt.PyJWTError as e:
        raise HTTPException(401, f"invalid token: {e}") from e


@app.on_event("startup")
def _startup():
    n = workflow.resume_pending()
    if n:
        print(f"resumed {n} pending checks")


@app.on_event("shutdown")
def _shutdown():
    # Let running checks and triage finish; anything cut off resumes on the next start.
    workflow.drain(10)


@app.get("/api/health")
def health():
    return {"ok": True, "vision": config.vision_mode(), "triage": config.triage_mode(), "demo": DEMO,
            "mcp": policy.MCP_RESOURCE, "claude_key_in_env": config.claude_key_in_env()}


# ---- demo sessions (local only) --------------------------------------------------------------

class SessionReq(BaseModel):
    role: Literal["homeowner", "underwriter", "operator"]
    case_id: Optional[str] = None


@app.post("/api/demo/session")
def demo_session(req: SessionReq):
    if not DEMO:
        raise HTTPException(404)
    if req.role == "homeowner":
        case_id = req.case_id or workflow.create_case("demo-homeowner", "Demo home, Altadena CA (fictional)")
        return {"token": policy.issue_token("homeowner", "demo-homeowner", cases=[case_id]), "case_id": case_id}
    return {"token": policy.issue_token(req.role, f"demo-{req.role}", cases=["*"])}


@app.get("/api/demo/samples")
def demo_samples():
    root = config.DATASETS_DIR / "demo_samples"
    if not root.exists():
        return []
    from .evals.demo_samples import SAMPLES
    order = list(SAMPLES)
    rows = [json.loads(p.read_text()) | {"name": p.name.replace(".truth.json", "")}
            for p in (root / "images").glob("*.truth.json")]
    return sorted(rows, key=lambda r: order.index(r["name"]) if r["name"] in order else len(order))


@app.get("/api/demo/samples/{name}/image")
def demo_sample_image(name: str):
    if not re.fullmatch(r"[a-z0-9_]+", name):
        raise HTTPException(400)
    return FileResponse(config.DATASETS_DIR / "demo_samples" / "images" / f"{name}.jpg")


# ---- cases and evidence -------------------------------------------------------------------

@app.get("/api/cases")
def list_cases(p: Principal = Depends(principal)):
    rows = store.q("SELECT * FROM cases ORDER BY created_at DESC LIMIT 100")
    return [r for r in rows if "*" in p.cases or r["id"] in p.cases]


@app.get("/api/cases/{case_id}")
def get_case(case_id: str, p: Principal = Depends(principal)):
    return workflow.case_view(p, case_id, "rest")


@app.post("/api/cases/{case_id}/items/{item}/evidence")
async def upload(case_id: str, item: str, file: UploadFile = File(...), p: Principal = Depends(principal),
                 idempotency_key: Optional[str] = Header(None), note: Optional[str] = Form(None)):
    data = await file.read()
    if len(data) > 15_000_000:
        raise HTTPException(413, "photo too large")
    return workflow.submit_evidence(p, case_id, item, data, idempotency_key, "rest", note=note)


@app.post("/api/cases/{case_id}/items/{item}/sample/{name}")
def upload_sample(case_id: str, item: str, name: str, p: Principal = Depends(principal),
                  idempotency_key: Optional[str] = Header(None)):
    if not re.fullmatch(r"[a-z0-9_]+", name):
        raise HTTPException(400)
    data = (config.DATASETS_DIR / "demo_samples" / "images" / f"{name}.jpg").read_bytes()
    return workflow.submit_evidence(p, case_id, item, data, idempotency_key, "rest")


@app.get("/api/evidence/{evidence_id}/image")
def evidence_image(evidence_id: str, p: Principal = Depends(principal)):
    ev = store.q1("SELECT * FROM evidence WHERE id=?", (evidence_id,))
    if not ev:
        raise HTTPException(404)
    if p.kind == "homeowner":
        require(p, "case:read", Resource("case", ev["case_id"], case_id=ev["case_id"]), "rest")
    else:
        require(p, "evidence:read", Resource("evidence", evidence_id, case_id=ev["case_id"]), "rest")
    return FileResponse(ev["image_path"], media_type="image/jpeg")


# ---- referrals ----------------------------------------------------------------------------

@app.get("/api/referrals")
def referrals(status: Optional[str] = None, p: Principal = Depends(principal)):
    return services.list_referrals(p, status, "rest")


@app.get("/api/referrals/{rid}")
def referral(rid: str, p: Principal = Depends(principal)):
    r = services.get_referral(p, rid, "rest")
    r["evidence_detail"] = services.get_evidence(p, rid, "rest")
    return r


class DecisionReq(BaseModel):
    decision: Literal["approve", "reject", "request_retake"]
    note: str = ""
    expected_version: int


@app.post("/api/referrals/{rid}/decision")
def decide(rid: str, req: DecisionReq, p: Principal = Depends(principal)):
    return services.decide_referral(p, rid, req.decision, req.note, req.expected_version, "rest")


# ---- skills, releases, evals --------------------------------------------------------------

def _manage(p: Principal, skill: str):
    require(p, "skill:manage", Resource("skill", skill), "rest")


@app.get("/api/skills")
def skills(p: Principal = Depends(principal)):
    require(p, "audit:read", Resource("registry", "all"), "rest")
    return registry.overview()


class ModeReq(BaseModel):
    mode: str


@app.post("/api/skills/{skill}/mode")
def set_mode(skill: str, req: ModeReq, p: Principal = Depends(principal)):
    _manage(p, skill)
    return registry.set_mode(skill, req.mode, p.label)


class PromoteReq(BaseModel):
    version: str
    shadow: bool = False
    gate_id: Optional[str] = None


@app.post("/api/skills/{skill}/promote")
def promote(skill: str, req: PromoteReq, p: Principal = Depends(principal)):
    _manage(p, skill)
    report = gate_mod.load_gate(req.gate_id) if req.gate_id else None
    return registry.promote(skill, req.version, p.label, shadow=req.shadow, gate_report=report)


@app.post("/api/skills/{skill}/rollback")
def rollback(skill: str, p: Principal = Depends(principal)):
    _manage(p, skill)
    return registry.rollback(skill, p.label)


@app.post("/api/skills/{skill}/clear-shadow")
def clear_shadow(skill: str, p: Principal = Depends(principal)):
    _manage(p, skill)
    return registry.clear_shadow(skill, p.label)


@app.get("/api/skills/{skill}/{version}/contract", response_class=PlainTextResponse)
def contract_text(skill: str, version: str, p: Principal = Depends(principal)):
    require(p, "audit:read", Resource("registry", skill), "rest")
    if version not in contracts.list_versions(skill):
        raise HTTPException(404)
    return (contracts.skill_dir(skill, version) / "skill.yaml").read_text()


@app.get("/api/evals/runs")
def eval_runs(p: Principal = Depends(principal)):
    require(p, "audit:read", Resource("evals", "all"), "rest")
    return runner.list_runs()


@app.get("/api/evals/runs/{run_id}")
def eval_run(run_id: str, p: Principal = Depends(principal)):
    require(p, "audit:read", Resource("evals", run_id), "rest")
    if not re.fullmatch(r"run_[\w-]+", run_id):
        raise HTTPException(400)
    return runner.load_run(run_id)


@app.get("/api/evals/gates")
def gates(skill: Optional[str] = None, p: Principal = Depends(principal)):
    require(p, "audit:read", Resource("evals", "gates"), "rest")
    return gate_mod.list_gates(skill)


@app.get("/api/evals/gates/{gate_id}")
def gate(gate_id: str, p: Principal = Depends(principal)):
    require(p, "audit:read", Resource("evals", gate_id), "rest")
    if not re.fullmatch(r"gate_[\w-]+", gate_id):
        raise HTTPException(400)
    return gate_mod.load_gate(gate_id)


@app.get("/api/evals/image/{dataset}/{case_id}")
def eval_image(dataset: str, case_id: str, p: Principal = Depends(principal)):
    require(p, "audit:read", Resource("evals", dataset), "rest")
    if not re.fullmatch(r"[\w-]+", dataset) or not re.fullmatch(r"[\w-]+", case_id):
        raise HTTPException(400)
    return FileResponse(config.DATASETS_DIR / dataset / "images" / f"{case_id}.jpg")


@app.get("/api/evals/decision/{run_id}/{case_id}")
def eval_decision(run_id: str, case_id: str, p: Principal = Depends(principal)):
    require(p, "audit:read", Resource("evals", run_id), "rest")
    run = runner.load_run(run_id)
    c = next((c for c in run["cases"] if c["id"] == case_id), None)
    if not c:
        raise HTTPException(404)
    d = store.q1("SELECT output_json FROM decisions WHERE id=?", (c["decision_id"],))
    return {"case": c, "output": json.loads(d["output_json"]) if d else None}


# ---- observability ------------------------------------------------------------------------

@app.get("/api/decisions")
def decisions(limit: int = 50, kind: Optional[str] = None, p: Principal = Depends(principal)):
    require(p, "audit:read", Resource("decisions", "all"), "rest")
    sql = ("SELECT id, trace_id, kind, skill, skill_version, model, contract_sha, code_sha, mode, case_id, item_type, evidence_id, outcome, "
           "applied, status, error, provider, latency_ms, cost_usd, cost_basis, created_at FROM decisions")
    args: tuple = ()
    if kind:
        sql += " WHERE kind=?"
        args = (kind,)
    return store.q(sql + " ORDER BY created_at DESC LIMIT ?", args + (min(limit, 500),))


@app.get("/api/stats")
def stats(p: Principal = Depends(principal)):
    require(p, "audit:read", Resource("decisions", "stats"), "rest")
    live = store.q("SELECT skill, skill_version, outcome, status, latency_ms, cost_usd FROM decisions "
                   "WHERE kind IN ('live','shadow')")
    by: dict = {}
    for d in live:
        k = f"{d['skill']}@{d['skill_version']}"
        s = by.setdefault(k, {"n": 0, "outcomes": {}, "lat": [], "cost": 0.0, "fallbacks": 0})
        s["n"] += 1
        s["outcomes"][d["outcome"]] = s["outcomes"].get(d["outcome"], 0) + 1
        s["lat"].append(d["latency_ms"] or 0)
        s["cost"] += d["cost_usd"] or 0
        s["fallbacks"] += d["status"] != "ok"
    for s in by.values():
        lat = sorted(s.pop("lat"))
        s["p95_latency_ms"] = lat[min(len(lat) - 1, int(0.95 * len(lat)))] if lat else None
    open_refs = store.q1("SELECT COUNT(*) n FROM referrals WHERE status='open'")["n"]
    denials = store.q1("SELECT COUNT(*) n FROM policy_log WHERE allowed=0")["n"]
    return {"by_version": by, "open_referrals": open_refs, "policy_denials": denials}


@app.get("/api/policy-log")
def policy_log(limit: int = 50, p: Principal = Depends(principal)):
    require(p, "audit:read", Resource("policy_log", "all"), "rest")
    return store.q("SELECT * FROM policy_log ORDER BY id DESC LIMIT ?", (min(limit, 500),))


@app.get("/api/audit")
def audit_log(limit: int = 50, p: Principal = Depends(principal)):
    require(p, "audit:read", Resource("audit", "all"), "rest")
    return store.q("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (min(limit, 500),))


@app.get("/api/export/human-decisions.jsonl", response_class=PlainTextResponse)
def export_decisions(p: Principal = Depends(principal)):
    """Logged human decisions next to what the skill and triage said: the raw material for a
    preference dataset and for new eval cases."""
    require(p, "audit:read", Resource("export", "human_decisions"), "rest")
    rows = store.q("SELECT case_id, item_type, payload, created_at FROM events WHERE type='human_decision' ORDER BY id")
    return "".join(json.dumps({**json.loads(r["payload"]), "case_id": r["case_id"], "item_type": r["item_type"],
                               "at": r["created_at"]}) + "\n" for r in rows)
