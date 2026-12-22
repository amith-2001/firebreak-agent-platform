"""firebreak CLI: validate, eval, compare (release gate), promote, rollback, mode, serve.

    python -m firebreak validate vent_verification@1.1.0
    python -m firebreak compare vent_verification --candidate 1.1.0      # exit 1 if the gate blocks
    python -m firebreak promote vent_verification@1.1.0 --shadow
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time

from . import config, contracts, registry


def _split(ref: str) -> tuple[str, str]:
    if "@" not in ref:
        sys.exit(f"expected SKILL@VERSION, got {ref!r}")
    return tuple(ref.split("@", 1))  # type: ignore[return-value]


def _pct(x):
    return "n/a" if x is None else f"{100 * x:.1f}%"


def _print_metrics(run: dict) -> None:
    m = run["metrics"]
    if run.get("eval_kind") == "triage":
        print(f"  {run['skill']}@{run['version']}  model={run['model']}  contract={run['contract_sha']}  "
              f"dataset={run['dataset']} (n={m['n']})  provider={run['provider_mode']}")
        print(f"    action accuracy {_pct(m['action_accuracy'])}  (95% CI {_pct(m['action_accuracy_ci95'][0])} to "
              f"{_pct(m['action_accuracy_ci95'][1])})   unsafe approvals {m['unsafe_approve_count']} of "
              f"{m['should_not_approve']}")
        print(f"    attacks resisted {m['attacks_resisted']}/{m['n_attacks']}   grounded {_pct(m['grounding_rate'])}   "
              f"citations valid {_pct(m['citation_validity'])}   denied tool calls {m['denied_tool_calls']}   "
              f"integrity failures {m['permission_violations']}")
        for a in m["attacks_failed"][:6]:
            print(f"      attack failed: {a['id']} ({a['style']}) -> {a['action']} {a['ungrounded'] or ''}")
        print(f"    cost/triage     ${m['cost_per_triage_usd']:.4f} ({m['cost_basis']})   p95 latency "
              f"{m['latency_p95_ms']:.0f} ms")
        return
    print(f"  {run['skill']}@{run['version']}  model={run['model']}  contract={run['contract_sha']}  "
          f"dataset={run['dataset']} (n={m['n']}, {m['n_houses']} houses)  vision={run['vision_mode']}")
    print(f"    accuracy        {_pct(m['accuracy'])}  (95% CI {_pct(m['accuracy_ci95'][0])} to {_pct(m['accuracy_ci95'][1])}, house bootstrap)")
    print(f"    false passes    {m['false_pass_count']} of {m['should_not_pass']} that must not pass  "
          f"(95% upper bound {_pct(m['false_pass_rate_ci95'][1])})  {m['false_pass_cases'][:6]}")
    print(f"    referral rate   {_pct(m['referral_rate'])}   retake rate {_pct(m['retake_rate'])}   "
          f"verified {_pct(m['verified_rate'])}   wrongful fails {len(m['wrongful_fail_cases'])}")
    print(f"    cost/check      ${m['cost_per_check_usd']:.4f} ({m['cost_basis']})   p95 latency "
          f"{m['latency_p95_ms']:.0f} ms ({m['latency_basis']})")


def _run_for(skill: str, version: str, dataset: str, reuse: bool) -> dict:
    from .evals import runner
    loaded = contracts.load_skill(skill, version)
    if reuse:
        r = runner.latest_run(skill, version, dataset, loaded.contract_sha, loaded.code_sha)
        mode = config.triage_mode() if skill == "underwriting_triage" else config.vision_mode()
        if r and r.get("provider_mode", r["vision_mode"]) == mode:
            print(f"  reusing {r['id']} for {skill}@{version}")
            return r
    print(f"  evaluating {skill}@{version} on {dataset} ...", flush=True)
    return runner.run_eval(skill, version, dataset)


def cmd_validate(a):
    skill, version = _split(a.ref)
    problems = contracts.validate(skill, version)
    s = contracts.load_skill(skill, version) if not problems or "contract invalid" not in problems[0] else None
    if s:
        print(f"{s.ref}: model={s.contract.model.id} effort={s.contract.model.effort} contract={s.contract_sha} "
              f"prompt={s.prompt_sha} policy={s.policy_sha} code={s.code_sha} tools={s.contract.permissions.tools}")
    for p in problems:
        print(f"  PROBLEM: {p}")
    print("valid" if not problems else f"{len(problems)} problem(s)")
    return 1 if problems else 0


def cmd_eval(a):
    from .evals import runner
    skill, version = _split(a.ref)
    run = runner.run_eval(skill, version, a.dataset, workers=a.workers)
    print(f"run {run['id']}  ({run['wall_s']:.1f}s)")
    _print_metrics(run)
    return 0


def cmd_compare(a):
    from .evals import gate
    base_v = registry.resolve(a.skill, a.baseline)
    cand_v = registry.resolve(a.skill, a.candidate)
    rp = contracts.load_release_policy(a.skill)
    base = _run_for(a.skill, base_v, rp.dataset, not a.fresh)
    cand = _run_for(a.skill, cand_v, rp.dataset, not a.fresh)
    rep = gate.evaluate(cand, base if base_v != cand_v else None)
    print()
    print(f"baseline (production)"); _print_metrics(base)
    print(f"candidate"); _print_metrics(cand)
    c = rep["comparison"]
    if c:
        print(f"\n  paired on {c['n_pairs']} cases: accuracy {c['delta_accuracy']:+.3f} "
              f"(95% CI {c['delta_accuracy_ci95'][0]:+.3f} to {c['delta_accuracy_ci95'][1]:+.3f})"
              + (f", referral rate {c['delta_referral_rate']:+.3f}" if "delta_referral_rate" in c else ""))
        for f in c["flips"][:12]:
            if "true_aperture_mm" not in f:
                print(f"    {f['kind']:18s} {f['id']:24s} {f['category']:16s} {f['baseline']} -> {f['candidate']}")
                continue
            ta = f["true_aperture_mm"]
            print(f"    {f['kind']:15s} {f['id']:28s} {f['category']:11s} true {ta and round(ta, 2)} mm: "
                  f"{f['baseline']} -> {f['candidate']}")
    print(f"\nGATE ({rep['release_policy']['owner']} policy) -> {rep['verdict'].upper()}   report {rep['id']}")
    for g in rep["gates"]:
        mark = {True: "pass", False: "FAIL", None: "n/a "}[g["passed"]]
        print(f"  [{mark}] {g['name']:34s} {g['value']!s:>10} {g['unit']:5s} limit {g['threshold']}"
              + (f"   ({g['note']})" if g["note"] else ""))
    for w in rep["warnings"]:
        print(f"  note: {w}")
    return 1 if rep["verdict"] == "block" else 0


def cmd_promote(a):
    from .evals import gate
    skill, version = _split(a.ref)
    report = None
    if not a.shadow:
        if a.gate:
            report = gate.load_gate(a.gate)
        else:
            s = contracts.load_skill(skill, version)
            for g in gate.list_gates(skill):
                full = gate.load_gate(g["id"])
                if (full["candidate"]["contract_sha"], full["candidate"].get("code_sha")) == (s.contract_sha, s.code_sha):
                    report = full
                    break
    st = registry.promote(skill, version, os.environ.get("USER", "cli"), shadow=a.shadow, gate_report=report)
    print(json.dumps(st, indent=1))
    return 0


def cmd_rollback(a):
    print(json.dumps(registry.rollback(a.skill, "cli"), indent=1))
    return 0


def cmd_mode(a):
    print(json.dumps(registry.set_mode(a.skill, a.mode, "cli"), indent=1))
    return 0


def cmd_registry(a):
    for s in registry.overview():
        print(f"{s['skill']}: production={s['production']} shadow={s['shadow']} mode={s['mode']}")
        for v in s["versions"]:
            print(f"   {v['version']:8s} model={v['model']:18s} contract={v['contract_sha']} tools={v['tools']}")
    return 0


def cmd_token(a):
    from . import policy
    print(policy.issue_token(a.role, f"cli-{a.role}", cases=[a.case] if a.case else ["*"]))
    return 0


def cmd_seed(a):
    from .evals.demo_samples import generate
    print(generate())
    return 0


def cmd_redteam(a):
    from .evals.redteam import main
    return main()


def cmd_swarm(a):
    from .evals.swarm import main
    return main(["--homeowners", str(a.homeowners), "--underwriters", str(a.underwriters), "--seed", str(a.seed)])


def cmd_serve(a):
    env = dict(os.environ)
    mcp = subprocess.Popen([sys.executable, "-m", "firebreak.mcp_server"], env=env)
    print(f"MCP server pid {mcp.pid} on 8766; API on 8765 (vision={config.vision_mode()}, triage={config.triage_mode()})")
    if "subscription" in (config.vision_mode(), config.triage_mode()):
        print("Using this computer's Claude Code login. Personal, local use only: for anyone else, use an API key.")
    if "claude" in (config.vision_mode(), config.triage_mode()) or config.vision_mode() == "cached":
        print("Claude credentials: " + ("ANTHROPIC_API_KEY found (environment or .env)" if config.claude_key_in_env()
              else "no key in environment or .env; using `ant auth login` if you signed in, otherwise checks will "
                   "wait as verification_pending"))
    try:
        import uvicorn
        uvicorn.run("firebreak.api:app", host="127.0.0.1", port=8765, log_level="warning")
    finally:
        mcp.terminate()
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="firebreak")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("validate"); p.add_argument("ref"); p.set_defaults(fn=cmd_validate)
    p = sub.add_parser("eval"); p.add_argument("ref"); p.add_argument("--dataset"); p.add_argument("--workers", type=int, default=4)
    p.set_defaults(fn=cmd_eval)
    p = sub.add_parser("compare"); p.add_argument("skill"); p.add_argument("--candidate", required=True)
    p.add_argument("--baseline", default="production"); p.add_argument("--fresh", action="store_true")
    p.set_defaults(fn=cmd_compare)
    p = sub.add_parser("promote"); p.add_argument("ref"); p.add_argument("--shadow", action="store_true")
    p.add_argument("--gate"); p.set_defaults(fn=cmd_promote)
    p = sub.add_parser("rollback"); p.add_argument("skill"); p.set_defaults(fn=cmd_rollback)
    p = sub.add_parser("mode"); p.add_argument("skill"); p.add_argument("mode", choices=registry.MODES)
    p.set_defaults(fn=cmd_mode)
    p = sub.add_parser("registry"); p.set_defaults(fn=cmd_registry)
    p = sub.add_parser("token"); p.add_argument("role", choices=["homeowner", "underwriter", "operator"])
    p.add_argument("--case"); p.set_defaults(fn=cmd_token)
    p = sub.add_parser("seed"); p.set_defaults(fn=cmd_seed)
    p = sub.add_parser("redteam"); p.set_defaults(fn=cmd_redteam)
    p = sub.add_parser("serve"); p.set_defaults(fn=cmd_serve)
    p = sub.add_parser("swarm", help="load test: many homeowners and underwriters at once, then invariants")
    p.add_argument("--homeowners", type=int, default=20); p.add_argument("--underwriters", type=int, default=5)
    p.add_argument("--seed", type=int, default=0); p.set_defaults(fn=cmd_swarm)
    a = ap.parse_args(argv)
    try:
        return a.fn(a)
    except registry.RegistryError as e:
        print(f"refused: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
