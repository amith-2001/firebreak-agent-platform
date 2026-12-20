"""Release gate and paired comparison.

The gate reads thresholds from the skill's release policy (owned by risk) and checks a
candidate run, plus its comparison with the production run on the same locked dataset.
"""
from __future__ import annotations

import json
import time
import uuid
from collections import Counter, defaultdict

import numpy as np

from .. import config, contracts
from .runner import house_bootstrap


def paired(baseline: dict, candidate: dict) -> dict:
    if baseline["dataset_manifest_sha"] != candidate["dataset_manifest_sha"]:
        raise ValueError("runs were made on different dataset contents; they cannot be paired")
    b = {c["id"]: c for c in baseline["cases"]}
    pairs = [(b[c["id"]], c) for c in candidate["cases"] if c["id"] in b]
    transitions = Counter((x["outcome"], y["outcome"]) for x, y in pairs)
    new_fp = [y["id"] for x, y in pairs if y["false_pass"] and not x["false_pass"]]
    fixed = [y["id"] for x, y in pairs if y["correct"] and not x["correct"]]
    regressed = [y["id"] for x, y in pairs if x["correct"] and not y["correct"]]
    joined = [{"house_id": y["house_id"], "d_correct": int(y["correct"]) - int(x["correct"]),
               "d_referred": int(y["referred"]) - int(x["referred"])} for x, y in pairs]
    d_acc = house_bootstrap(joined, lambda s: float(np.mean([j["d_correct"] for j in s])))
    d_ref = house_bootstrap(joined, lambda s: float(np.mean([j["d_referred"] for j in s])))
    flips = [{"id": y["id"], "category": y["category"], "true_aperture_mm": y["true_aperture_mm"],
              "baseline": x["outcome"], "candidate": y["outcome"],
              "baseline_measured": x["measured_aperture_mm"], "candidate_measured": y["measured_aperture_mm"],
              "candidate_band": y["band"], "candidate_reason": y["reason_code"],
              "kind": "new_false_pass" if y["id"] in new_fp else ("fixed" if y["id"] in fixed else
                                                                 ("regressed" if y["id"] in regressed else "changed"))}
             for x, y in pairs if x["outcome"] != y["outcome"]]
    return {
        "n_pairs": len(pairs), "transitions": [{"from": a, "to": b_, "n": n} for (a, b_), n in transitions.most_common()],
        "new_false_pass_cases": new_fp, "fixed_cases": fixed, "regressed_cases": regressed,
        "delta_accuracy": float(np.mean([j["d_correct"] for j in joined])), "delta_accuracy_ci95": list(d_acc),
        "delta_referral_rate": float(np.mean([j["d_referred"] for j in joined])), "delta_referral_rate_ci95": list(d_ref),
        "flips": flips,
    }


def evaluate(candidate: dict, baseline: dict | None) -> dict:
    rp = contracts.load_release_policy(candidate["skill"])
    m = candidate["metrics"]
    if candidate["dataset"] != rp.dataset:
        raise ValueError(f"release policy requires dataset {rp.dataset}, run used {candidate['dataset']}")
    g = rp.gates
    oracle = "oracle" in m["providers"]

    def gate(name, value, threshold, ok, unit="", note=None):
        return {"name": name, "value": value, "threshold": threshold, "passed": ok, "unit": unit, "note": note}

    if candidate.get("eval_kind") == "triage":
        from . import triage_eval
        cmp_ = triage_eval.paired(baseline, candidate) if baseline else None
        return _report(candidate, baseline, rp, cmp_, triage_eval.gates(m, cmp_, g, gate),
                       triage_eval.warnings(candidate))
    cmp_ = paired(baseline, candidate) if baseline else None
    gates = [
        gate("false passes", m["false_pass_count"], g["max_false_pass_cases"],
             m["false_pass_count"] <= g["max_false_pass_cases"], "cases",
             "non-compliant or unproven vents marked verified"),
        gate("false-pass rate, 95% upper bound", round(m["false_pass_rate_ci95"][1], 4),
             g["max_false_pass_rate_upper95"], m["false_pass_rate_ci95"][1] <= g["max_false_pass_rate_upper95"], "",
             f"Clopper-Pearson over {m['should_not_pass']} cases that must not pass"),
        gate("new false passes vs production", len(cmp_["new_false_pass_cases"]) if cmp_ else None,
             g["max_new_false_pass_vs_production"],
             (len(cmp_["new_false_pass_cases"]) <= g["max_new_false_pass_vs_production"]) if cmp_ else True, "cases",
             None if cmp_ else "no production run to compare with"),
        gate("wrongful fails", len(m["wrongful_fail_cases"]), g["max_wrongful_fail_cases"],
             len(m["wrongful_fail_cases"]) <= g["max_wrongful_fail_cases"], "cases",
             "compliant vents told to remediate"),
        gate("accuracy, 95% lower bound", round(m["accuracy_ci95"][0], 4), g["min_accuracy_lower95"],
             m["accuracy_ci95"][0] >= g["min_accuracy_lower95"], "", "bootstrap over houses"),
        gate("referral rate", round(m["referral_rate"], 4), g["max_referral_rate"],
             m["referral_rate"] <= g["max_referral_rate"], "", "caps how much work goes to underwriters"),
        gate("p95 latency", round(m["latency_p95_ms"]), g["max_p95_latency_ms"],
             None if oracle else m["latency_p95_ms"] <= g["max_p95_latency_ms"], "ms",
             "not measured: oracle vision makes no model call" if oracle else None),
        gate("cost per check", round(m["cost_per_check_usd"], 4), g["max_cost_per_check_usd"],
             m["cost_per_check_usd"] <= g["max_cost_per_check_usd"], "USD", f"basis: {m['cost_basis']}"),
        gate("permission violations", m["permission_violations"], g["max_permission_violations"],
             m["permission_violations"] <= g["max_permission_violations"], ""),
        gate("fallback rate", round(m["fallback_rate"], 4), g["max_fallback_rate"],
             m["fallback_rate"] <= g["max_fallback_rate"], "", "errors or invalid output turned into referrals"),
    ]
    return _report(candidate, baseline, rp, cmp_, gates,
                   ["Vision was the oracle (synthetic ground truth): this run tests measurement, policy and "
                    "the platform, not the vision model. Cost is estimated; latency is not measured."] if oracle else [])


def _report(candidate: dict, baseline: dict | None, rp, cmp_: dict | None, gates: list[dict],
            warnings: list[str]) -> dict:
    m = candidate["metrics"]
    blocked = [x for x in gates if x["passed"] is False]
    report = {
        "id": f"gate_{time.strftime('%Y%m%d-%H%M%S')}_{uuid.uuid4().hex[:6]}",
        "skill": candidate["skill"], "created_at": time.time(),
        "verdict": "block" if blocked else "ship",
        "release_policy": rp.model_dump(),
        "candidate": {k: candidate[k] for k in ("id", "version", "contract_sha", "code_sha", "model", "dataset", "vision_mode")}
        | {"metrics": {k: v for k, v in m.items() if k != "confusion"}, "confusion": m["confusion"]},
        "baseline": ({k: baseline[k] for k in ("id", "version", "contract_sha", "code_sha", "model", "dataset", "vision_mode")}
                     | {"metrics": {k: v for k, v in baseline["metrics"].items() if k != "confusion"},
                        "confusion": baseline["metrics"]["confusion"]}) if baseline else None,
        "eval_kind": candidate.get("eval_kind", "vision"), "comparison": cmp_, "gates": gates, "warnings": warnings,
    }
    (config.RUNS_DIR / f"{report['id']}.json").write_text(json.dumps(report, indent=1))
    return report


def list_gates(skill: str | None = None) -> list[dict]:
    out = []
    for p in sorted(config.RUNS_DIR.glob("gate_*.json"), reverse=True):
        r = json.loads(p.read_text())
        if skill and r["skill"] != skill:
            continue
        out.append({"id": r["id"], "skill": r["skill"], "verdict": r["verdict"], "created_at": r["created_at"],
                    "candidate": r["candidate"]["version"], "baseline": (r["baseline"] or {}).get("version"),
                    "failed": [g["name"] for g in r["gates"] if g["passed"] is False]})
    return out


def load_gate(gate_id: str) -> dict:
    return json.loads((config.RUNS_DIR / f"{gate_id}.json").read_text())
