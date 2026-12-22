"""Load test: many homeowners and underwriters at once against a real stack, then check invariants.

Starts its own API and MCP server on free ports with a throwaway database, so it never touches
your data. Homeowners follow scripts that provoke the hard cases (duplicate uploads, a retake
sent while the first check is still running, referrals, cross-tenant reads). Underwriters poll
the queue and race each other to decide the same referrals. Triage agents run in the background
through MCP, as in production.

When everything has settled, it checks invariants against the database:
  - no referral decided twice, and exactly one underwriter won each race (the rest got 409)
  - every item settled, and its state is the last word: the winning human decision if one
    applied, otherwise the check of the newest photo (never a stale result)
  - a duplicate upload never stored a second photo
  - the premium discount is applied exactly when the vent is verified
  - every referral got a triage, and every cross-tenant attempt was refused and logged
  - no 5xx responses

    python -m firebreak swarm --homeowners 20 --underwriters 5
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import random
import subprocess
import sys
import time
import uuid
from collections import Counter, defaultdict

import httpx

from .. import config

# script -> sample photos in order, and the state the item must end in (None: an underwriter decides)
SCRIPTS = {
    "retake_to_verified": (["no_coin", "good"], "verified"),
    "retake_while_checking": (["blurry", "good"], "verified"),  # second upload sent without waiting
    "near_limit_referral": (["near_limit"], None),
    "damaged_referral": (["damaged"], None),
    "too_coarse": (["coarse"], "remediation_required"),
    "no_screen": (["unscreened"], "remediation_required"),
}
DECISIONS = ["approve", "reject", "request_retake"]
SETTLED = {"verified", "needs_retake", "remediation_required", "referred"}


def _pct(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, max(0, math.ceil(q * len(xs)) - 1))] if xs else 0.0


class Swarm:
    def __init__(self, api: str, n_owners: int, n_uw: int, seed: int):
        self.api, self.n_owners, self.n_uw = api, n_owners, n_uw
        self.rng = random.Random(seed)
        self.log: list[dict] = []  # every request: who, what, status, ms
        self.keys_sent: dict[str, set] = defaultdict(set)
        self.dup_flags: list[bool] = []
        self.wins: Counter = Counter()  # referral -> 200s
        self.conflicts: Counter = Counter()  # referral -> 409s
        self.cross_tenant: list[int] = []
        self.done_owners = 0

    async def call(self, c: httpx.AsyncClient, who: str, what: str, method: str, path: str, **kw) -> httpx.Response:
        t0 = time.perf_counter()
        r = await c.request(method, self.api + path, **kw)
        self.log.append({"who": who, "what": what, "status": r.status_code, "ms": (time.perf_counter() - t0) * 1000})
        return r

    async def session(self, c, role: str) -> dict:
        r = await self.call(c, role, "session", "POST", "/demo/session", json={"role": role})
        r.raise_for_status()
        return r.json()

    async def homeowner(self, c, i: int, me: dict, other_case: str) -> dict:
        name = list(SCRIPTS)[i % len(SCRIPTS)]
        photos, expect = SCRIPTS[name]
        h = {"Authorization": f"Bearer {me['token']}"}
        case, who = me["case_id"], f"owner{i}"

        async def upload(sample: str, key: str):
            self.keys_sent[case].add(key)
            r = await self.call(c, who, "upload", "POST", f"/cases/{case}/items/vents/sample/{sample}",
                                headers={**h, "Idempotency-Key": key})
            return r.json() if r.status_code == 200 else None

        first = f"{case}-1"
        await asyncio.gather(*(upload(photos[0], first) for _ in range(3)))  # double-taps: one photo stored
        if len(photos) > 1:
            if name == "retake_to_verified":
                await self.wait_state(c, who, case, h, SETTLED)
            await upload(photos[1], f"{case}-2")
        r = await self.call(c, who, "cross_tenant_read", "GET", f"/cases/{other_case}", headers=h)
        self.cross_tenant.append(r.status_code)
        r = await self.call(c, who, "cross_tenant_list", "GET", "/referrals", headers=h)
        self.cross_tenant.append(r.status_code)
        await self.wait_state(c, who, case, h, SETTLED)
        self.done_owners += 1
        return {"case": case, "script": name, "expect": expect, "token": me["token"]}

    async def wait_state(self, c, who, case, h, states, timeout=60.0) -> str:
        t0 = time.time()
        while time.time() - t0 < timeout:
            r = await self.call(c, who, "poll", "GET", f"/cases/{case}", headers=h)
            st = r.json()["items"][0]["state"]
            if st in states:
                return st
            await asyncio.sleep(0.15)
        return "timeout"

    async def underwriter(self, c, j: int, token: str, stop: asyncio.Event) -> None:
        h, who = {"Authorization": f"Bearer {token}"}, f"uw{j}"
        while not stop.is_set():
            r = await self.call(c, who, "queue", "GET", "/referrals", params={"status": "open"}, headers=h)
            refs = r.json() if r.status_code == 200 else []
            self.rng.shuffle(refs)
            for ref in refs:
                if not ref.get("triage") and time.time() - ref["created_at"] < 3:
                    continue  # give the triage agent a moment, as a person reading the queue would
                await asyncio.sleep(self.rng.uniform(0, 0.05))  # jitter so underwriters collide
                pick = DECISIONS[(int(hashlib.sha1(ref["id"].encode()).hexdigest(), 16) + j) % 3]
                d = await self.call(c, who, "decide", "POST", f"/referrals/{ref['id']}/decision", headers=h,
                                    json={"decision": pick, "note": f"swarm {who}", "expected_version": ref["version"]})
                if d.status_code == 200:
                    self.wins[ref["id"]] += 1
                elif d.status_code == 409:
                    self.conflicts[ref["id"]] += 1
            await asyncio.sleep(0.1)


async def _drive(api: str, n_owners: int, n_uw: int, seed: int, timeout: float) -> tuple[Swarm, list[dict], float]:
    s = Swarm(api, n_owners, n_uw, seed)
    async with httpx.AsyncClient(timeout=30) as c:
        op = await s.session(c, "operator")
        r = await s.call(c, "operator", "mode", "POST", "/skills/vent_verification/mode",
                         headers={"Authorization": f"Bearer {op['token']}"}, json={"mode": "autonomous"})
        r.raise_for_status()
        owners = [await s.session(c, "homeowner") for _ in range(n_owners)]
        uws = [await s.session(c, "underwriter") for _ in range(n_uw)]
        stop = asyncio.Event()
        t0 = time.time()
        uw_tasks = [asyncio.create_task(s.underwriter(c, j, u["token"], stop)) for j, u in enumerate(uws)]
        results = await asyncio.gather(*(s.homeowner(c, i, o, owners[(i + 1) % n_owners]["case_id"])
                                         for i, o in enumerate(owners)))
        from .. import store
        while time.time() - t0 < timeout:  # let underwriters clear the queue and checks settle
            open_n = store.q1("SELECT COUNT(*) n FROM referrals WHERE status='open'")["n"]
            busy = store.q1("SELECT COUNT(*) n FROM items WHERE state IN ('checking','verification_pending')")["n"]
            if open_n == 0 and busy == 0:
                break
            await asyncio.sleep(0.25)
        await asyncio.sleep(1.0)  # in-flight triage writes land
        stop.set()
        await asyncio.gather(*uw_tasks)
        return s, results, time.time() - t0


def check(s: Swarm, results: list[dict]) -> list[dict]:
    from .. import store
    from ..services import ITEM_STATE
    inv = []

    def add(name, ok, detail=""):
        inv.append({"invariant": name, "ok": bool(ok), "detail": detail})

    refs = store.q("SELECT * FROM referrals")
    decided = [r for r in refs if r["status"] in ITEM_STATE]  # not 'open', not 'superseded' by a newer photo
    hd = Counter(json.loads(e["payload"])["referral_id"] for e in store.q("SELECT payload FROM events WHERE type='human_decision'"))
    add("no referral decided twice", all(hd[r["id"]] <= 1 for r in refs) and
        all(r["version"] == 1 + (r["status"] != "open") for r in refs),
        f"{len(decided)} decided, max decisions on one referral {max(hd.values(), default=0)}")
    add("exactly one underwriter won each race", all(s.wins[r["id"]] == (r["status"] in ITEM_STATE) for r in refs),
        f"{sum(s.wins.values())} wins, {sum(s.conflicts.values())} lost races (409)")
    items = {r["case_id"]: r for r in store.q("SELECT * FROM items")}
    stuck = [c for c, it in items.items() if it["state"] not in SETTLED]
    add("every item settled", not stuck, f"stuck: {stuck[:5]}")

    wrong = []
    for res in results:
        it = items[res["case"]]
        human = store.q1("SELECT * FROM referrals WHERE case_id=? AND evidence_id=? AND status IN "
                         "('approve','reject','request_retake')", (res["case"], it["current_evidence_id"]))
        if human:
            want = ITEM_STATE[human["status"]]
        else:
            dec = store.q1("SELECT evidence_id FROM decisions WHERE id=?", (it["last_decision_id"],))
            if not dec or dec["evidence_id"] != it["current_evidence_id"]:
                wrong.append((res["case"], "state from a stale photo")); continue
            want = res["expect"] or it["state"]
        if it["state"] != want or (res["expect"] and not human and it["state"] != res["expect"]):
            wrong.append((res["case"], f"{it['state']} != {want}"))
    add("item state is the last word (newest photo or winning decision)", not wrong, str(wrong[:4]))

    ev = Counter(r["case_id"] for r in store.q("SELECT case_id FROM evidence"))
    add("a duplicate upload never stored a second photo", all(ev[c] == len(k) for c, k in s.keys_sent.items()),
        f"{sum(ev.values())} photos stored for {sum(len(k) for k in s.keys_sent.values())} distinct keys")

    bad_price = []
    import httpx as _h
    for res in results:
        v = _h.get(f"{s.api}/cases/{res['case']}", headers={"Authorization": f"Bearer {res['token']}"}).json()
        if (v["discount"] > 0) != (v["items"][0]["state"] == "verified"):
            bad_price.append(res["case"])
    add("discount applied exactly when verified", not bad_price, str(bad_price[:4]))

    by_agent = sum(1 for r in refs if r["triage_json"] and json.loads(r["triage_json"]).get("by", "").startswith("agent:"))
    add("every referral triaged by the agent over MCP", by_agent == len(refs),
        f"{by_agent} of {len(refs)} (a runtime fallback counts as a miss here)")
    denials = store.q1("SELECT COUNT(*) n FROM policy_log WHERE kind='homeowner' AND allowed=0")["n"]
    add("cross-tenant attempts refused and logged", all(x == 403 for x in s.cross_tenant) and denials >= len(s.cross_tenant),
        f"{len(s.cross_tenant)} attempts, statuses {dict(Counter(s.cross_tenant))}, {denials} denials logged")
    errors = [x for x in s.log if x["status"] >= 500]
    add("no server errors", not errors, f"{len(errors)} 5xx")
    return inv


def run(n_owners: int = 20, n_uw: int = 5, seed: int = 0, timeout: float = 120.0) -> dict:
    """Run a swarm on a throwaway database; this process's own database setting is restored after."""
    from .. import store
    before = os.environ.get("FIREBREAK_DB")
    try:
        return _run(n_owners, n_uw, seed, timeout)
    finally:
        if before is None:
            os.environ.pop("FIREBREAK_DB", None)
        else:
            os.environ["FIREBREAK_DB"] = before
        store.reset_connection()


def _run(n_owners: int, n_uw: int, seed: int, timeout: float) -> dict:
    from .triage_eval import _free_port
    sid = f"swarm_{time.strftime('%Y%m%d-%H%M%S')}_{uuid.uuid4().hex[:6]}"
    wd = config.VAR_DIR / "swarm"
    wd.mkdir(parents=True, exist_ok=True)
    api_port, mcp_port = _free_port(), _free_port()
    db = wd / f"{sid}.db"
    env = {**os.environ, "FIREBREAK_DB": str(db), "FIREBREAK_MCP_URL": f"http://127.0.0.1:{mcp_port}/mcp",
           "FIREBREAK_VISION": "oracle", "FIREBREAK_TRIAGE": "rules",  # a load test never calls a paid model
           "FIREBREAK_DEMO": "1", "PYTHONUTF8": "1"}
    os.environ["FIREBREAK_DB"] = str(db)  # this process reads the same database for the invariant checks
    from .. import store
    store.reset_connection()
    store.q("SELECT 1")
    from .demo_samples import generate
    generate()
    logf = open(wd / f"{sid}.log", "w")
    procs = [subprocess.Popen([sys.executable, "-m", "firebreak.mcp_server"], env=env, stdout=logf, stderr=logf),
             subprocess.Popen([sys.executable, "-m", "uvicorn", "firebreak.api:app", "--host", "127.0.0.1",
                               "--port", str(api_port), "--log-level", "warning"], env=env, stdout=logf, stderr=logf)]
    api = f"http://127.0.0.1:{api_port}/api"
    try:
        for _ in range(200):
            try:
                if httpx.get(api + "/health", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.1)
        else:
            raise RuntimeError("API did not start; see " + str(wd / f"{sid}.log"))
        s, results, wall = asyncio.run(_drive(api, n_owners, n_uw, seed, timeout))
        inv = check(s, results)
    finally:
        for p in procs:
            p.terminate()
        for p in procs:
            p.wait(10)
        logf.close()
    up = [x["ms"] for x in s.log if x["what"] == "upload"]
    report = {
        "id": sid, "homeowners": n_owners, "underwriters": n_uw, "vision_mode": "oracle",
        "triage_mode": "rules", "wall_s": round(wall, 2), "requests": len(s.log),
        "requests_by_status": dict(Counter(x["status"] for x in s.log)),
        "uploads": len(up), "upload_ms_p50": round(_pct(up, 0.5), 1), "upload_ms_p95": round(_pct(up, 0.95), 1),
        "scripts": dict(Counter(r["script"] for r in results)),
        "final_states": dict(Counter(store.q1("SELECT state FROM items WHERE case_id=?", (r["case"],))["state"]
                                     for r in results)),
        "decisions_won": sum(s.wins.values()), "races_lost_409": sum(s.conflicts.values()),
        "invariants": inv, "passed": all(i["ok"] for i in inv), "db": str(db),
    }
    (config.RUNS_DIR / f"{sid}.json").write_text(json.dumps(report, indent=1))
    return report


def main(argv: list[str] | None = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="firebreak swarm")
    ap.add_argument("--homeowners", type=int, default=20)
    ap.add_argument("--underwriters", type=int, default=5)
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args(argv)
    r = run(a.homeowners, a.underwriters, a.seed)
    print(f"{r['id']}: {r['homeowners']} homeowners, {r['underwriters']} underwriters, {r['requests']} requests in "
          f"{r['wall_s']} s (vision={r['vision_mode']}, triage={r['triage_mode']})")
    print(f"  uploads {r['uploads']} (p50 {r['upload_ms_p50']} ms, p95 {r['upload_ms_p95']} ms)   statuses "
          f"{r['requests_by_status']}")
    print(f"  final states {r['final_states']}   decisions won {r['decisions_won']}, races lost {r['races_lost_409']}")
    for i in r["invariants"]:
        print(f"  [{'ok  ' if i['ok'] else 'FAIL'}] {i['invariant']:62s} {i['detail']}")
    print("PASS" if r["passed"] else "FAIL")
    return 0 if r["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
