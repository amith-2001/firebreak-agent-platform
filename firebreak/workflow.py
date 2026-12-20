"""The per-item workflow: a deterministic state machine in code. The skill is called
inside the `checking` state; the code, not the model, decides what happens next.

    awaiting_evidence -> checking -> verified | needs_retake | remediation_required
                                   | referred | verification_pending
    referred -> (underwriter) verified | remediation_required | needs_retake

Recovery: idempotency keys on upload, evidence revisions so a late result for an old
photo is dropped, safe fallbacks from the runtime, and pending checks resumed on start.
"""
from __future__ import annotations

import concurrent.futures
import hashlib
import io
import json
import logging
import threading
import time
from pathlib import Path

from PIL import Image

from . import config, registry, store
from .policy import SYSTEM, Principal, Resource, autonomy_effect, issue_token, principal_from_claims, decode, \
    MCP_RESOURCE, require
from .runtime import run_skill

log = logging.getLogger("firebreak.workflow")
VENT_SKILL = "vent_verification"
TRIAGE_SKILL = "underwriting_triage"
ITEMS = {"vents": VENT_SKILL}
DISCOUNTS = {"vents": 0.06}  # illustrative only, not a filed rate
_bg = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="workflow")
_pending: set[concurrent.futures.Future] = set()
_pending_lock = threading.Lock()


def _background(fn, *args) -> concurrent.futures.Future:
    """Run a workflow step on the background pool and track it, so drain() can wait for it."""
    f = _bg.submit(_safe, fn, *args)
    with _pending_lock:
        _pending.add(f)

    def done(fut):
        with _pending_lock:
            _pending.discard(fut)
    f.add_done_callback(done)
    return f


def drain(timeout: float = 60.0) -> bool:
    """Wait until no background step is running, including steps that earlier steps started
    (a check starts a triage). True if everything finished. Tests call this before switching
    databases; a server can call it on shutdown."""
    deadline = time.monotonic() + timeout
    while True:
        with _pending_lock:
            fs = list(_pending)
        if not fs:
            return True
        left = deadline - time.monotonic()
        if left <= 0:
            return False
        concurrent.futures.wait(fs, timeout=left)


def create_case(homeowner: str, label: str, base_premium: float = 4200.0) -> str:
    cid = store.new_id("case")
    with store.tx() as c:
        c.execute("INSERT INTO cases(id,homeowner,label,base_premium,created_at) VALUES (?,?,?,?,?)",
                  (cid, homeowner, label, base_premium, store.now()))
        for item in ITEMS:
            c.execute("INSERT INTO items(case_id,item_type,state,revision,updated_at) VALUES (?,?,?,?,?)",
                      (cid, item, "awaiting_evidence", 0, store.now()))
        store.event(c, cid, None, "case_created", {"homeowner": homeowner})
    return cid


def _strip_metadata(data: bytes) -> bytes:
    """Drop EXIF (GPS, device) from uploads. Images without metadata keep their exact bytes."""
    img = Image.open(io.BytesIO(data))
    if not img.getexif() and "exif" not in img.info:
        return data
    from PIL import ImageOps
    img = ImageOps.exif_transpose(img).convert("RGB")
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=95)
    return out.getvalue()


def submit_evidence(p: Principal, case_id: str, item_type: str, data: bytes, idempotency_key: str | None,
                    via: str, run_async: bool = True, note: str | None = None) -> dict:
    require(p, "evidence:write", Resource("case", case_id, case_id=case_id), via)
    if item_type not in ITEMS:
        raise ValueError(f"unknown item {item_type}")
    if idempotency_key:
        prev = store.q1("SELECT * FROM evidence WHERE case_id=? AND item_type=? AND idempotency_key=?",
                        (case_id, item_type, idempotency_key))
        if prev:
            return {"evidence_id": prev["id"], "revision": prev["revision"], "duplicate": True}
    data = _strip_metadata(data)
    sha = hashlib.sha256(data).hexdigest()
    path = config.EVIDENCE_DIR / f"{sha}.jpg"
    if not path.exists():
        path.write_bytes(data)
    eid = store.new_id("ev")
    with store.tx() as c:
        if idempotency_key:  # check again under the write lock: two taps can both pass the check above
            prev = c.execute("SELECT id, revision FROM evidence WHERE case_id=? AND item_type=? AND idempotency_key=?",
                             (case_id, item_type, idempotency_key)).fetchone()
            if prev:
                return {"evidence_id": prev["id"], "revision": prev["revision"], "duplicate": True}
        item = c.execute("SELECT revision FROM items WHERE case_id=? AND item_type=?", (case_id, item_type)).fetchone()
        rev = item["revision"] + 1
        c.execute("INSERT INTO evidence(id,case_id,item_type,revision,image_path,image_sha,idempotency_key,note,"
                  "created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                  (eid, case_id, item_type, rev, str(path), sha, idempotency_key, (note or "")[:500] or None,
                   store.now()))
        c.execute("UPDATE items SET state='checking', current_evidence_id=?, revision=?, updated_at=? "
                  "WHERE case_id=? AND item_type=?", (eid, rev, store.now(), case_id, item_type))
        # A newer photo supersedes any open referral on an older one.
        c.execute("UPDATE referrals SET status='superseded', version=version+1 WHERE case_id=? AND item_type=? "
                  "AND status='open'", (case_id, item_type))
        store.event(c, case_id, item_type, "evidence_received", {"evidence_id": eid, "revision": rev, "sha": sha[:12]})
    if run_async:
        _background(check_evidence, eid)
    else:
        check_evidence(eid)
    return {"evidence_id": eid, "revision": rev, "duplicate": False}


def _safe(fn, *a):
    try:
        fn(*a)
    except Exception:  # noqa: BLE001 - background work must never die silently
        log.exception("background task failed: %s%s", fn.__name__, a)


def check_evidence(evidence_id: str) -> None:
    ev = store.q1("SELECT * FROM evidence WHERE id=?", (evidence_id,))
    skill = ITEMS[ev["item_type"]]
    st = registry.state(skill)
    inputs = {"evidence_id": ev["id"], "image_path": ev["image_path"], "image_sha": ev["image_sha"]}
    ctx = dict(case_id=ev["case_id"], item_type=ev["item_type"], evidence_id=ev["id"], subject_id=ev["case_id"])
    result = None
    if st["mode"] != "disabled":
        result = run_skill(skill, st["production"], inputs, principal=SYSTEM, kind="live", mode=st["mode"], **ctx)
    if st["shadow"]:
        run_skill(skill, st["shadow"], inputs, principal=SYSTEM, kind="shadow", mode="shadow", **ctx)
    complete_check(evidence_id, result, st["mode"])


def complete_check(evidence_id: str, result, mode: str) -> None:
    ev = store.q1("SELECT * FROM evidence WHERE id=?", (evidence_id,))
    out = result.output if result else None
    outcome = out["outcome"] if out else "referred"
    referral_id = None
    with store.tx() as c:
        item = c.execute("SELECT * FROM items WHERE case_id=? AND item_type=?",
                         (ev["case_id"], ev["item_type"])).fetchone()
        if item["current_evidence_id"] != evidence_id:
            store.event(c, ev["case_id"], ev["item_type"], "stale_result_dropped",
                        {"evidence_id": evidence_id, "current": item["current_evidence_id"]})
            return
        if outcome == "verification_pending":
            c.execute("UPDATE items SET state='verification_pending', last_decision_id=?, updated_at=? "
                      "WHERE case_id=? AND item_type=?",
                      (result.decision_id, store.now(), ev["case_id"], ev["item_type"]))
            store.event(c, ev["case_id"], ev["item_type"], "verification_pending", {"error": result.error})
            return
        state, to_queue, qreason = autonomy_effect(mode, outcome)
        c.execute("UPDATE items SET state=?, last_decision_id=?, updated_at=? WHERE case_id=? AND item_type=?",
                  (state, result.decision_id if result else None, store.now(), ev["case_id"], ev["item_type"]))
        if result:
            c.execute("UPDATE decisions SET applied=1 WHERE id=?", (result.decision_id,))
        store.event(c, ev["case_id"], ev["item_type"], "check_completed",
                    {"evidence_id": evidence_id, "skill_outcome": outcome, "applied_state": state, "mode": mode,
                     "decision_id": result.decision_id if result else None})
        if to_queue:
            referral_id = store.new_id("ref")
            c.execute("INSERT INTO referrals(id,case_id,item_type,evidence_id,decision_id,status,reason_code,reason,"
                      "region_json,suggestion,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                      (referral_id, ev["case_id"], ev["item_type"], evidence_id,
                       result.decision_id if result else None, "open",
                       qreason or (out or {}).get("reason_code", "manual"),
                       (out or {}).get("reason", "Skill disabled: manual review."),
                       json.dumps((out or {}).get("boxes", [])),
                       json.dumps(out) if out and mode != "shadow" else None, store.now()))
            store.event(c, ev["case_id"], ev["item_type"], "referral_created", {"referral_id": referral_id})
    if referral_id:
        _background(run_triage, referral_id)


def run_triage(referral_id: str) -> dict | None:
    """Triage runs as an agent with a task-scoped token: one case, one referral, no decide."""
    ref = store.q1("SELECT * FROM referrals WHERE id=?", (referral_id,))
    st = registry.state(TRIAGE_SKILL)
    if st["mode"] == "disabled":
        return None
    token = issue_token("agent", f"triage:{referral_id}", cases=[ref["case_id"]], referrals=[referral_id],
                        skill=TRIAGE_SKILL, ttl_s=600)
    agent = principal_from_claims(decode(token, MCP_RESOURCE))
    r = run_skill(TRIAGE_SKILL, st["production"], {"referral_id": referral_id}, principal=agent, kind="live",
                  mode=st["mode"], case_id=ref["case_id"], item_type=ref["item_type"], subject_id=referral_id,
                  task={"token": token})
    if r.status != "ok":
        with store.tx() as c:  # the safe fallback still lands in the queue, marked as failed triage
            c.execute("UPDATE referrals SET triage_json=? WHERE id=? AND triage_json IS NULL",
                      (json.dumps({**r.output, "by": "runtime-fallback", "error": r.error}), referral_id))
    return r.to_dict()


def resume_pending() -> int:
    rows = store.q("SELECT current_evidence_id FROM items WHERE state IN ('checking','verification_pending') "
                   "AND current_evidence_id IS NOT NULL")
    for r in rows:
        _background(check_evidence, r["current_evidence_id"])
    return len(rows)


def case_view(p: Principal, case_id: str, via: str) -> dict:
    require(p, "case:read", Resource("case", case_id, case_id=case_id), via)
    case = store.q1("SELECT * FROM cases WHERE id=?", (case_id,))
    if not case:
        from .services import NotFound
        raise NotFound(case_id)
    items = []
    discount = 0.0
    for it in store.q("SELECT * FROM items WHERE case_id=?", (case_id,)):
        dec = store.q1("SELECT * FROM decisions WHERE id=?", (it["last_decision_id"],)) if it["last_decision_id"] else None
        ref = store.q1("SELECT * FROM referrals WHERE case_id=? AND item_type=? ORDER BY created_at DESC LIMIT 1",
                       (case_id, it["item_type"]))
        if it["state"] == "verified":
            discount += DISCOUNTS[it["item_type"]] * case["base_premium"]
        attempts = store.q("SELECT e.id, e.revision, e.created_at, d.outcome, d.output_json, d.skill_version, d.model, "
                           "d.latency_ms, d.cost_usd, d.provider, d.trace_id FROM evidence e LEFT JOIN decisions d "
                           "ON d.evidence_id=e.id AND d.kind='live' WHERE e.case_id=? AND e.item_type=? "
                           "ORDER BY e.revision DESC", (case_id, it["item_type"]))
        items.append({**it, "discount_rate": DISCOUNTS[it["item_type"]],
                      "decision": json.loads(dec["output_json"]) if dec else None,
                      "decision_meta": {k: dec[k] for k in ("id", "skill_version", "model", "latency_ms", "cost_usd",
                                                           "provider", "trace_id", "mode")} if dec else None,
                      "referral": {k: ref[k] for k in ("id", "status", "reason_code", "decided_by", "decision_note")}
                      if ref else None,
                      "attempts": [{**{k: a[k] for k in a if k != "output_json"},
                                    "output": json.loads(a["output_json"]) if a["output_json"] else None}
                                   for a in attempts]})
    events = store.q("SELECT type, item_type, payload, created_at FROM events WHERE case_id=? ORDER BY id DESC LIMIT 30",
                     (case_id,))
    return {"case": case, "items": items, "premium": case["base_premium"] - discount, "discount": discount,
            "events": [{**e, "payload": json.loads(e["payload"] or "null")} for e in events]}
