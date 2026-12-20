"""Platform tests: measurement against ground truth, policy boundaries, runtime safety,
workflow recovery, and the gate's pairing logic."""
from __future__ import annotations

import json
import textwrap

import cv2
import numpy as np
import pytest

from firebreak import config, contracts, policy, runtime, services, store, workflow
from firebreak.evals.synth import VentSpec, render
from firebreak.skills.vent import measure as M


@pytest.fixture(autouse=True)
def tmp_db(tmp_path, monkeypatch):
    monkeypatch.setenv("FIREBREAK_DB", str(tmp_path / "t.db"))
    store.reset_connection()
    yield
    store.reset_connection()


def _jpeg_roundtrip(img):
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 92])
    return cv2.imdecode(buf, cv2.IMREAD_COLOR)


@pytest.mark.parametrize("ap,wire,k,angle,bright", [
    (2.4, 0.6, 11.0, 0.0, True), (1.8, 0.8, 13.0, 12.0, False), (3.05, 0.55, 9.0, -15.0, True),
    (6.3, 0.6, 12.0, 4.0, True),   # 1/4" mesh with thin wire: the 2nd harmonic rivals the fundamental
    (1.2, 0.7, 14.0, 20.0, True),
])
def test_measurement_recovers_known_opening(ap, wire, k, angle, bright):
    img, t = render(VentSpec(aperture_mm=ap, wire_mm=wire, px_per_mm=k, angle_deg=angle, wires_brighter=bright,
                             seed=int(ap * 100)))
    g = M.to_gray(_jpeg_roundtrip(img))
    scale = M.coin_scale(g, t["coin_box"])
    mesh = M.mesh_measure(g, t["screen_box"], bright)
    band = M.aperture_band(mesh, scale)
    assert abs(band["pitch_mm"] - (ap + wire)) < 0.1, "pitch must not lock onto a harmonic"
    assert abs(band["aperture_mm"] - ap) < 0.1
    assert band["aperture_low_mm"] <= ap <= band["aperture_high_mm"]


def test_blur_is_detected_not_measured():
    img, t = render(VentSpec(aperture_mm=3.25, wire_mm=0.6, px_per_mm=11, blur_sigma=5.5, seed=3))
    mesh = M.mesh_measure(M.to_gray(img), t["screen_box"], True)
    assert mesh.blur_px > 2.0 or mesh.blur_px > 0.35 * mesh.wire_px


def test_model_id_must_be_pinned():
    with pytest.raises(ValueError):
        contracts.ModelSpec(provider="anthropic", id="${VISION_MODEL}")
    with pytest.raises(ValueError):
        contracts.ModelSpec(provider="anthropic", id="claude-latest")


def test_policy_default_deny_and_case_isolation():
    a, b = workflow.create_case("a", "A"), workflow.create_case("b", "B")
    agent = policy.Principal("triage:x", "agent", frozenset(policy.ROLE_SCOPES["agent"]), frozenset({a}),
                             referrals=frozenset({"ref_a"}))
    assert not policy.authorize(agent, "referral:decide", policy.Resource("referral", "ref_a", a, "ref_a"), "test").allowed
    assert not policy.authorize(agent, "referral:read", policy.Resource("referral", "ref_b", b, "ref_b"), "test").allowed
    assert not policy.authorize(agent, "referral:read", policy.Resource("referral", "ref_a2", a, "ref_a2"), "test").allowed
    assert policy.authorize(agent, "referral:read", policy.Resource("referral", "ref_a", a, "ref_a"), "test").allowed
    owner = policy.Principal("o", "homeowner", frozenset(policy.ROLE_SCOPES["homeowner"]), frozenset({a}))
    assert not policy.authorize(owner, "evidence:write", policy.Resource("case", b, b), "test").allowed
    denials = store.q("SELECT * FROM policy_log WHERE allowed=0")
    assert len(denials) == 4


def test_operator_cannot_decide_referrals():
    assert "referral:decide" not in policy.ROLE_SCOPES["operator"]
    assert "referral:decide" not in policy.ROLE_SCOPES["agent"]


@pytest.mark.parametrize("mode,outcome,expect", [
    ("autonomous", "verified", ("verified", False)), ("supervised", "verified", ("referred", True)),
    ("supervised", "needs_retake", ("needs_retake", False)), ("shadow", "verified", ("referred", True)),
    ("assist", "remediation_required", ("referred", True)), ("disabled", "verified", ("referred", True)),
])
def test_autonomy_modes(mode, outcome, expect):
    state, queue, _ = policy.autonomy_effect(mode, outcome)
    assert (state, queue) == expect


def bad_output_skill(inputs, ctx):
    return {"outcome": "approved!!", "reason": 7}


def greedy_skill(inputs, ctx):
    ctx.use_tool("underwriting.decide_referral")
    return {}


@pytest.mark.parametrize("entry,code", [("bad_output_skill", "invalid_output"), ("greedy_skill", "permission_denied")])
def test_runtime_turns_bad_skills_into_safe_referrals(tmp_path, monkeypatch, entry, code):
    d = tmp_path / "skills" / "probe" / "0.1.0"
    d.mkdir(parents=True)
    (d / "skill.yaml").write_text(textwrap.dedent(f"""
        name: probe
        version: 0.1.0
        owner: test
        description: test
        entrypoint: tests.test_platform:{entry}
        io: {{input: vent_evidence.v1, output: verification_verdict.v1}}
        model: {{provider: none, id: none}}
        permissions: {{tools: [vision.detect_vent]}}
        eval_dataset: none
    """))
    monkeypatch.setattr(config, "SKILLS_DIR", tmp_path / "skills")
    contracts.load_skill.cache_clear()
    r = runtime.run_skill("probe", "0.1.0", {"evidence_id": "e", "image_path": "x", "image_sha": "y"},
                          principal=policy.SYSTEM, kind="eval")
    contracts.load_skill.cache_clear()
    assert r.status == "fallback"
    assert r.output["outcome"] == "referred" and r.output["reason_code"] == code
    row = store.q1("SELECT * FROM decisions WHERE id=?", (r.decision_id,))
    assert row["status"] == "fallback" and row["contract_sha"]


def _sample(name):
    from firebreak.evals.demo_samples import generate
    generate()
    return (config.DATASETS_DIR / "demo_samples" / "images" / f"{name}.jpg").read_bytes()


def test_workflow_retake_idempotency_and_stale_results(monkeypatch):
    monkeypatch.setenv("FIREBREAK_VISION", "oracle")
    from firebreak import registry
    registry.set_mode("vent_verification", "autonomous", "test")
    case = workflow.create_case("h", "H")
    owner = policy.issue_token("homeowner", "h", cases=[case])
    p = policy.principal_from_claims(policy.decode(owner, policy.API_AUD))
    r1 = workflow.submit_evidence(p, case, "vents", _sample("no_coin"), "k1", "test", run_async=False)
    assert store.q1("SELECT state FROM items WHERE case_id=?", (case,))["state"] == "needs_retake"
    again = workflow.submit_evidence(p, case, "vents", _sample("no_coin"), "k1", "test", run_async=False)
    assert again == {**r1, "duplicate": True}
    workflow.submit_evidence(p, case, "vents", _sample("good"), "k2", "test", run_async=False)
    view = workflow.case_view(p, case, "test")
    assert view["items"][0]["state"] == "verified" and view["discount"] > 0
    # A result for an older photo must not overwrite the newer one.
    old = store.q1("SELECT id FROM evidence WHERE case_id=? AND revision=1", (case,))["id"]
    fake = runtime.RunResult(output={"outcome": "remediation_required"}, decision_id=None, trace_id="t", status="ok",
                             error=None, latency_ms=0, cost_usd=0, cost_basis="none", skill="vent_verification",
                             version="1.0.0", contract_sha="x", provider="test")
    workflow.complete_check(old, fake, "autonomous")
    assert store.q1("SELECT state FROM items WHERE case_id=?", (case,))["state"] == "verified"
    assert store.q1("SELECT COUNT(*) n FROM events WHERE type='stale_result_dropped'")["n"] == 1


def test_referral_decision_uses_optimistic_concurrency(monkeypatch):
    case = workflow.create_case("h", "H")
    rid = store.new_id("ref")
    with store.tx() as c:
        c.execute("INSERT INTO items(case_id,item_type,state,revision,updated_at) VALUES (?,?,?,?,?) "
                  "ON CONFLICT DO NOTHING", (case, "vents", "referred", 1, store.now()))
        c.execute("INSERT INTO referrals(id,case_id,item_type,evidence_id,status,reason_code,reason,created_at) "
                  "VALUES (?,?,?,?,?,?,?,?)", (rid, case, "vents", "ev", "open", "near_limit", "r", store.now()))
    uw = policy.Principal("u", "underwriter", frozenset(policy.ROLE_SCOPES["underwriter"]), frozenset({"*"}))
    services.decide_referral(uw, rid, "approve", "", 1, "test")
    with pytest.raises(services.Conflict):
        services.decide_referral(uw, rid, "reject", "", 1, "test")


def test_gate_pairing_flags_new_false_passes():
    from firebreak.evals.gate import paired
    base = {"dataset_manifest_sha": "m", "cases": [
        {"id": "1", "house_id": "a", "outcome": "needs_retake", "correct": True, "false_pass": False, "referred": False,
         "category": "no_coin", "true_aperture_mm": 3.4, "measured_aperture_mm": None, "band": [None, None],
         "reason_code": "x"}]}
    cand = {"dataset_manifest_sha": "m", "cases": [{**base["cases"][0], "outcome": "verified", "correct": False,
                                                    "false_pass": True}]}
    out = paired(base, cand)
    assert out["new_false_pass_cases"] == ["1"] and out["flips"][0]["kind"] == "new_false_pass"
    with pytest.raises(ValueError):
        paired(base, {**cand, "dataset_manifest_sha": "other"})


def test_promotion_needs_a_ship_gate_for_this_exact_build():
    from firebreak import registry
    s = contracts.load_skill("vent_verification", "1.1.0")
    good = {"id": "g1", "verdict": "ship", "gates": [],
            "candidate": {"contract_sha": s.contract_sha, "code_sha": s.code_sha}}
    for report, msg in [(None, "needs a gate report"),
                        ({**good, "verdict": "block"}, "verdict is 'block'"),
                        ({**good, "candidate": {**good["candidate"], "code_sha": "stale"}}, "different skill code")]:
        with pytest.raises(registry.RegistryError, match=msg):
            registry.promote("vent_verification", "1.1.0", "test", gate_report=report)
    assert store.q1("SELECT COUNT(*) n FROM audit WHERE action='promote_refused'")["n"] == 3
    assert registry.promote("vent_verification", "1.1.0", "test", gate_report=good)["production"] == "1.1.0"
    assert registry.rollback("vent_verification", "test")["production"] == "1.0.0"


def test_hashes_ignore_line_endings():
    from firebreak.evals import dataset as ds
    unix = b'{"id": 1}\n{"id": 2}\n'
    assert ds.manifest_sha(unix) == ds.manifest_sha(unix.replace(b"\n", b"\r\n"))
    assert contracts._sha(b"a: 1\nb: 2\n") == contracts._sha(b"a: 1\r\nb: 2\r\n")
