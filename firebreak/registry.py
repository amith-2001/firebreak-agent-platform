"""Skill registry: which version is in production or shadow, the autonomy mode, and
promote / rollback with an audit trail. Promotion runs the release gate first."""
from __future__ import annotations

import json

from . import contracts, store

MODES = ("disabled", "shadow", "assist", "supervised", "autonomous")


class RegistryError(Exception):
    pass


def state(skill: str) -> dict:
    row = store.q1("SELECT * FROM skill_state WHERE skill=?", (skill,))
    if row is None:
        versions = contracts.list_versions(skill)
        if not versions:
            raise RegistryError(f"unknown skill {skill}")
        with store.tx() as c:
            c.execute("INSERT OR IGNORE INTO skill_state(skill,production,shadow,mode,updated_at) VALUES (?,?,?,?,?)",
                      (skill, versions[0], None, "supervised", store.now()))
        row = store.q1("SELECT * FROM skill_state WHERE skill=?", (skill,))
    return row


def resolve(skill: str, ref: str) -> str:
    """'production' / 'shadow' / a concrete version -> concrete version."""
    if ref in ("production", "shadow"):
        v = state(skill)[ref]
        if not v:
            raise RegistryError(f"{skill} has no {ref} version")
        return v
    if ref not in contracts.list_versions(skill):
        raise RegistryError(f"{skill}@{ref} does not exist")
    return ref


def set_mode(skill: str, mode: str, actor: str) -> dict:
    if mode not in MODES:
        raise RegistryError(f"mode must be one of {MODES}")
    old = state(skill)["mode"]
    with store.tx() as c:
        c.execute("UPDATE skill_state SET mode=?, updated_at=? WHERE skill=?", (mode, store.now(), skill))
    store.audit(actor, "set_mode", skill, {"from": old, "to": mode})
    return state(skill)


def promote(skill: str, version: str, actor: str, *, shadow: bool = False, gate_report: dict | None = None) -> dict:
    """Promote a version. Production promotion requires a passing gate report for that
    exact contract and code hash on the release policy's dataset. Refusals are audited too."""
    try:
        loaded = _check_promotion(skill, version, shadow, gate_report)
    except RegistryError as e:
        store.audit(actor, "promote_refused", f"{skill}@{version}",
                    {"reason": str(e), "gate_run": (gate_report or {}).get("id")})
        raise
    st = state(skill)
    col = "shadow" if shadow else "production"
    with store.tx() as c:
        c.execute(f"UPDATE skill_state SET {col}=?, updated_at=? WHERE skill=?", (version, store.now(), skill))
    store.audit(actor, "promote_shadow" if shadow else "promote", f"{skill}@{version}",
                {"previous": st[col], "contract_sha": loaded.contract_sha, "code_sha": loaded.code_sha,
                 "gate_run": (gate_report or {}).get("id")})
    return state(skill)


def _check_promotion(skill: str, version: str, shadow: bool, gate_report: dict | None):
    problems = contracts.validate(skill, version)
    if problems:
        raise RegistryError("validate failed: " + "; ".join(problems))
    loaded = contracts.load_skill(skill, version)
    if not shadow:
        if gate_report is None:
            raise RegistryError("production promotion needs a gate report (run `firebreak compare`)")
        cand = gate_report.get("candidate", {})
        if cand.get("contract_sha") != loaded.contract_sha:
            raise RegistryError("gate report was produced for a different contract hash")
        if cand.get("code_sha") != loaded.code_sha:
            raise RegistryError("gate report was produced for different skill code (re-run `firebreak compare`)")
        if gate_report.get("verdict") != "ship":
            raise RegistryError(f"gate verdict is {gate_report.get('verdict')!r}: "
                                + "; ".join(g["name"] for g in gate_report.get("gates", []) if g["passed"] is False))
    return loaded


def clear_shadow(skill: str, actor: str) -> dict:
    st = state(skill)
    with store.tx() as c:
        c.execute("UPDATE skill_state SET shadow=NULL, updated_at=? WHERE skill=?", (store.now(), skill))
    store.audit(actor, "clear_shadow", skill, {"previous": st["shadow"]})
    return state(skill)


def rollback(skill: str, actor: str) -> dict:
    """Return production to the version it held before the last promotion."""
    rows = store.q("SELECT * FROM audit WHERE action IN ('promote','rollback') AND target LIKE ? "
                   "ORDER BY id DESC", (f"{skill}%",))
    for r in rows:
        prev = json.loads(r["detail"] or "{}").get("previous")
        if r["action"] == "promote" and prev:
            cur = state(skill)["production"]
            with store.tx() as c:
                c.execute("UPDATE skill_state SET production=?, updated_at=? WHERE skill=?", (prev, store.now(), skill))
            store.audit(actor, "rollback", f"{skill}@{prev}", {"previous": cur})
            return state(skill)
    raise RegistryError(f"no earlier production version of {skill} to roll back to")


def overview() -> list[dict]:
    out = []
    for name in contracts.list_skills():
        st = state(name)
        versions = []
        for v in contracts.list_versions(name):
            s = contracts.load_skill(name, v)
            versions.append({"version": v, "model": s.contract.model.id, "effort": s.contract.model.effort,
                             "contract_sha": s.contract_sha, "code_sha": s.code_sha, "prompt_sha": s.prompt_sha, "policy_sha": s.policy_sha,
                             "tools": s.contract.permissions.tools, "description": s.contract.description,
                             "notes": s.contract.notes, "policy": s.contract.policy})
        out.append({"skill": name, "production": st["production"], "shadow": st["shadow"], "mode": st["mode"],
                    "versions": versions,
                    "release_policy": contracts.load_release_policy(name).model_dump()})
    return out
