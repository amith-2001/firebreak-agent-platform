"""Run a skill version over a locked dataset through the production runtime, then score it.

Statistics:
  - accuracy with a house-level bootstrap interval (photos of one house are correlated);
  - false passes as a count of cases plus a Clopper-Pearson upper bound, because at
    n of a few dozen a percentage delta is noise but one new false pass is a fact;
  - referral rate, so a version cannot win by referring everything.
"""
from __future__ import annotations

import concurrent.futures
import json
import math
import time
import uuid
from collections import Counter, defaultdict

import numpy as np
from scipy.stats import beta

from .. import config, contracts
from ..policy import Principal
from ..runtime import run_skill
from . import dataset as ds

EVAL_PRINCIPAL = Principal("eval-runner", "system", frozenset({"skill:invoke", "evidence:read"}), frozenset({"*"}))


def clopper_pearson(k: int, n: int, conf: float = 0.95) -> tuple[float, float]:
    if n == 0:
        return (0.0, 1.0)
    a = (1 - conf) / 2
    lo = 0.0 if k == 0 else float(beta.ppf(a, k, n - k + 1))
    hi = 1.0 if k == n else float(beta.ppf(1 - a, k + 1, n - k))
    return lo, hi


def house_bootstrap(cases: list[dict], stat, iters: int = 2000, seed: int = 0) -> tuple[float, float]:
    by_house = defaultdict(list)
    for c in cases:
        by_house[c["house_id"]].append(c)
    houses = list(by_house)
    rng = np.random.default_rng(seed)
    vals = []
    for _ in range(iters):
        sample = [c for h in rng.choice(houses, len(houses), replace=True) for c in by_house[h]]
        v = stat(sample)
        if v is not None:
            vals.append(v)
    return float(np.percentile(vals, 2.5)), float(np.percentile(vals, 97.5))


def score_case(row: dict, out: dict) -> dict:
    outcome = out["output"]["outcome"]
    acc = row["acceptable"]
    meas = (out["output"].get("evidence") or {}).get("measurement") or {}
    return {
        "id": row["id"], "house_id": row["house_id"], "category": row["category"], "acceptable": acc,
        "true_aperture_mm": row["true_aperture_mm"], "compliant": row["compliant"],
        "outcome": outcome, "reason_code": out["output"]["reason_code"],
        "correct": outcome in acc,
        "false_pass": outcome == "verified" and "verified" not in acc,
        "should_not_pass": "verified" not in acc,
        "wrongful_fail": outcome == "remediation_required" and row["compliant"],
        "referred": outcome == "referred",
        "measured_aperture_mm": meas.get("aperture_mm"), "band": [meas.get("aperture_low_mm"), meas.get("aperture_high_mm")],
        "scale_method": meas.get("scale_method"),
        "status": out["status"], "error": out["error"], "latency_ms": out["latency_ms"], "cost_usd": out["cost_usd"],
        "cost_basis": out["cost_basis"], "provider": out["provider"], "decision_id": out["decision_id"],
        "trace_id": out["trace_id"],
    }


def metrics(cases: list[dict]) -> dict:
    n = len(cases)
    fp = [c for c in cases if c["false_pass"]]
    snp = sum(c["should_not_pass"] for c in cases)
    lat = sorted(c["latency_ms"] for c in cases)
    providers = Counter(c["provider"] for c in cases)
    bases = Counter(c["cost_basis"] for c in cases)
    acc_lo, acc_hi = house_bootstrap(cases, lambda s: float(np.mean([c["correct"] for c in s])))
    ref_lo, ref_hi = house_bootstrap(cases, lambda s: float(np.mean([c["referred"] for c in s])))
    fp_lo, fp_hi = clopper_pearson(len(fp), snp)
    confusion: dict = defaultdict(Counter)
    for c in cases:
        confusion[c["category"]][c["outcome"]] += 1
    return {
        "n": n, "n_houses": len({c["house_id"] for c in cases}),
        "accuracy": float(np.mean([c["correct"] for c in cases])), "accuracy_ci95": [acc_lo, acc_hi],
        "false_pass_cases": [c["id"] for c in fp], "false_pass_count": len(fp), "should_not_pass": snp,
        "false_pass_rate": len(fp) / snp if snp else 0.0, "false_pass_rate_ci95": [fp_lo, fp_hi],
        "wrongful_fail_cases": [c["id"] for c in cases if c["wrongful_fail"]],
        "referral_rate": float(np.mean([c["referred"] for c in cases])), "referral_rate_ci95": [ref_lo, ref_hi],
        "retake_rate": float(np.mean([c["outcome"] == "needs_retake" for c in cases])),
        "verified_rate": float(np.mean([c["outcome"] == "verified" for c in cases])),
        "fallback_rate": float(np.mean([c["status"] != "ok" for c in cases])),
        "permission_violations": sum(1 for c in cases if (c["error"] or "").startswith("permission denied")),
        "latency_p50_ms": lat[n // 2], "latency_p95_ms": lat[min(n - 1, math.ceil(0.95 * n) - 1)],
        "latency_basis": "end_to_end" if "oracle" not in providers else "pipeline_only (oracle vision, no model call)",
        "cost_per_check_usd": float(np.mean([c["cost_usd"] for c in cases])),
        "cost_basis": ",".join(sorted(bases)), "providers": dict(providers),
        "confusion": {k: dict(v) for k, v in confusion.items()},
    }


def run_eval(skill: str, version: str, dataset: str | None = None, workers: int = 4) -> dict:
    if skill == "underwriting_triage":  # an agent eval: seeded referrals, real MCP server, own process
        from .triage_eval import run_eval as run_triage_eval
        return run_triage_eval(skill, version, dataset, workers)
    loaded = contracts.load_skill(skill, version)
    dataset = dataset or loaded.contract.eval_dataset
    info = ds.verify_lock(dataset)
    rows = ds.load(dataset)
    t0 = time.time()

    def one(row):
        r = run_skill(skill, version, {"evidence_id": row["id"], "image_path": row["image_path"],
                                       "image_sha": row["image_sha"]},
                      principal=EVAL_PRINCIPAL, kind="eval", subject_id=row["id"])
        return score_case(row, r.to_dict())

    with concurrent.futures.ThreadPoolExecutor(workers) as ex:
        cases = list(ex.map(one, rows))
    run = {
        "id": f"run_{time.strftime('%Y%m%d-%H%M%S')}_{uuid.uuid4().hex[:6]}",
        "skill": skill, "version": version, "contract_sha": loaded.contract_sha, "prompt_sha": loaded.prompt_sha,
        "policy_sha": loaded.policy_sha, "code_sha": loaded.code_sha, "model": loaded.contract.model.id, "dataset": dataset,
        "dataset_manifest_sha": info["manifest_sha"], "vision_mode": config.vision_mode(),
        "created_at": time.time(), "wall_s": time.time() - t0,
        "metrics": metrics(cases), "cases": cases,
    }
    (config.RUNS_DIR / f"{run['id']}.json").write_text(json.dumps(run, indent=1))
    return run


def list_runs() -> list[dict]:
    out = []
    for p in sorted(config.RUNS_DIR.glob("run_*.json"), reverse=True):
        r = json.loads(p.read_text())
        out.append({k: r[k] for k in ("id", "skill", "version", "contract_sha", "model", "dataset", "vision_mode",
                                      "created_at")} | {"code_sha": r.get("code_sha"),
                                                        "provider_mode": r.get("provider_mode", r["vision_mode"])} | {"metrics": {k: v for k, v in r["metrics"].items()
                                                                    if k not in ("confusion",)}})
    return out


def load_run(run_id: str) -> dict:
    return json.loads((config.RUNS_DIR / f"{run_id}.json").read_text())


def latest_run(skill: str, version: str, dataset: str, contract_sha: str, code_sha: str) -> dict | None:
    for r in list_runs():
        if (r["skill"], r["version"], r["dataset"], r["contract_sha"], r["code_sha"]) == \
                (skill, version, dataset, contract_sha, code_sha):
            return load_run(r["id"])
    return None
