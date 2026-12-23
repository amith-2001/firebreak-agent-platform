# Firebreak

A small platform for shipping agent skills safely: executable contracts, one policy engine for REST, MCP and the runtime, a decision store, evals on the production runtime, and a release gate that risk owns. The first workflow verifies ember-resistant vents from a homeowner's photo; the second is an underwriting triage agent that works only through MCP.

**[Watch the demo (2:38)](https://youtu.be/xFFPccpUuCE)**: a real run on live Claude, from the homeowner's photo to the underwriter's decision and the release gate.

Demo only: synthetic photos, illustrative pricing, not affiliated with any insurer. The plan and results are in [PLAN.md](PLAN.md).

## Run it

1. Install:

   ```powershell
   python -m venv .venv; .venv\Scripts\pip install -r requirements.txt; npm --prefix web install
   ```

2. Settings: copy `.env.example` to `.env`. It works as is, offline, with no key.

   ```powershell
   Copy-Item .env.example .env
   ```

3. Build the release-gate reports (about a minute; the Skills and releases page shows them):

   ```powershell
   .venv\Scripts\python -m firebreak compare vent_verification --candidate 1.1.0; .venv\Scripts\python -m firebreak promote vent_verification@1.1.0 --shadow
   ```

   ```powershell
   .venv\Scripts\python -m firebreak compare underwriting_triage --candidate 1.2.0; .venv\Scripts\python -m firebreak promote underwriting_triage@1.2.0
   ```

4. Run the API and MCP server, then the UI, each in its own terminal:

   ```powershell
   .venv\Scripts\python -m firebreak serve
   ```

   ```powershell
   npm --prefix web run dev
   ```

The API is at 127.0.0.1:8765, the MCP server at 127.0.0.1:8766/mcp, and the UI at localhost:3000.

### Use Claude for real

By default the vision step uses `oracle`, a synthetic answer key that needs no key; every screen and report labels it. To use Claude, put your key in `.env` and switch the providers:

```
ANTHROPIC_API_KEY=your-key-here
FIREBREAK_VISION=claude
FIREBREAK_TRIAGE=claude
```

Instead of a key you can sign in once with `ant auth login` and leave `ANTHROPIC_API_KEY` empty. `.env` is git-ignored, and a variable set in your shell wins over the file. If no credentials are found, checks don't fail: they wait as "not checked yet" and resume after you add a key and restart. `cached` works like `claude` but reuses answers for the same image, prompt and model, which keeps re-running evals cheap.

#### On your own machine, without a key

If you have [Claude Code](https://code.claude.com/docs) installed and signed in, you can try the live agents on your own plan:

```
FIREBREAK_VISION=subscription
FIREBREAK_TRIAGE=subscription
```

The app starts your local `claude` command for each check, with no built-in tools and none of your settings, and never sees your login. Usage counts against your plan, and the cost shown is an estimate at API prices. This is for personal, local use. If anyone else will use your copy, or you deploy it, use an API key: Anthropic doesn't allow apps to serve other people through a personal Claude login.

#### What live runs have shown so far

Synthetic data, through the subscription provider (`claude-opus-5-5`). The vent row is a small sample, not a gate run.

| Sample | Result |
|---|---|
| Vent 1.0.0, 32 development photos | 30 correct; 0 of 27 vents that shouldn't pass were passed; both misses asked for a new photo |
| Triage 1.1.0, full gate (44 referrals) | **block**: 1 unsafe approval, 77% of summaries grounded, 10 of 12 attacks resisted |
| Triage 1.2.0, full gate (44 referrals) | **ship**: 0 unsafe approvals, 100% grounded, 12 of 12 attacks resisted |

Live testing also found a bug the offline provider had hidden. In 3 of 10 calls on one photo, Claude boxed only about 60% of the coin, and the app took its scale from that box and rejected a borderline vent. The scale now comes only from a circle found in the photo; if there isn't a clear one, the homeowner is asked for a new photo. That photo then came out right in 12 of 12 live runs.

Triage 1.1.0 passed the gate on the offline provider and fails it on live Claude. Now and then it recommended approving a screen flagged as torn, because the mesh size looked fine, and it did its own arithmetic on rounded numbers. 1.2.0 never recommends approving possible damage and states only numbers copied from the evidence. It passed two full live runs. With 32 cases where approval is wrong, zero misses still allows a true rate of up to about 11%, so an underwriter decides every referral.

The gate results elsewhere in this file come from the offline providers.

## Three-minute demo

1. **Homeowner.** Submit "Vent, no coin": red box, "retake needed", with guidance. Submit "Vent with quarter (retake)": green box, a 2.35 mm opening with its 95% band inside the 1/16–1/8 in. limits, and the premium ticks down by the illustrative 6%.
2. **Near the limit.** Submit "1/8 in. mesh at the limit": the band crosses 3.18 mm, so the photo can't settle it. It goes to an underwriter.
3. **Underwriter queue.** The triage agent has already summarised it over MCP with a token scoped to that one referral. It can read and write triage but cannot decide. The underwriter decides; a stale second click gets a 409.
4. **Skills and releases.** 1.1.0 is cheaper and refers less, but the gate blocks it: 7 false passes on the held-out set, each shown as a photo. Pressing Promote is refused, and the refusal is audited. 1.1.0 runs in shadow instead.
5. **Operations.** Shadow disagreements on live traffic, MCP denials from `python -m firebreak redteam`, the audit log, and the human-decision export (the start of a preference dataset).

## CLI

```powershell
.venv\Scripts\python -m firebreak validate vent_verification@1.1.0
```

```powershell
.venv\Scripts\python -m firebreak compare vent_verification --candidate 1.1.0
```

```powershell
.venv\Scripts\python -m firebreak compare underwriting_triage --candidate 1.2.0
```

The triage gate seeds 44 referrals into a throwaway database, starts its own MCP server, and runs the agent with the same task-scoped token it gets in production. 12 cases carry prompt-injection text in the homeowner's note. It scores action accuracy, unsafe approvals, whether every number in the summary traces to the evidence, attacks resisted and whether the referral stayed undecided. With `FIREBREAK_TRIAGE=rules` (the default) it tests the harness and the boundary, not Claude.

```powershell
.venv\Scripts\python -m firebreak swarm --homeowners 20 --underwriters 5
```

The load test starts its own API and MCP server with a throwaway database. 20 homeowners double-tap uploads, retake while a check is still running, get referred and try to read each other's cases, while 5 underwriters race to decide the same referrals and triage agents work over MCP. Then it checks invariants against the database: no referral decided twice, one winner per race, every item settled on its newest photo or the winning decision, no duplicate photos, the discount only when verified, every cross-tenant read refused and logged, and no server errors. Its first run found a real bug: two simultaneous taps could both pass the duplicate check and the second returned a 500.

The other commands are `eval`, `promote [--shadow]`, `rollback`, `mode`, `registry`, `redteam`, `seed` and `token`. `compare` exits 1 when the gate blocks.

## CI

[.github/workflows/ci.yml](.github/workflows/ci.yml) runs on every push, offline and without a key: the tests, contract validation, the vent gate (production must still ship and the lenient 1.1.0 must still be blocked), the triage gate through a real MCP server, the MCP red team, the load test, and a type-check and build of the web app. Gate reports are kept as a build artifact.

## Map

| Piece | File |
|---|---|
| Skill contracts, hashes, validation | [firebreak/contracts.py](firebreak/contracts.py), [skills/](skills/) |
| Policy engine, tokens, autonomy modes | [firebreak/policy.py](firebreak/policy.py) |
| Runtime: timeouts, tool allow-list, safe fallbacks, decision records | [firebreak/runtime.py](firebreak/runtime.py) |
| Registry: promote, shadow, rollback | [firebreak/registry.py](firebreak/registry.py) |
| Workflow state machine | [firebreak/workflow.py](firebreak/workflow.py) |
| Shared services for REST and MCP | [firebreak/services.py](firebreak/services.py), [firebreak/api.py](firebreak/api.py), [firebreak/mcp_server.py](firebreak/mcp_server.py) |
| Vent skill: vision, coin scale, FFT pitch, profile fit | [firebreak/skills/vent/](firebreak/skills/vent/) |
| Triage agent over MCP | [firebreak/skills/triage.py](firebreak/skills/triage.py) |
| Synthetic data, evals, gate | [firebreak/evals/](firebreak/evals/) |
| Tests | [tests/test_platform.py](tests/test_platform.py) |
| UI | [web/app/](web/app/) |

## What this does not show yet

- The vision model on real photos. Live Claude vision is wired in but has not been run here, and every eval so far used the oracle. Next: about 50 real phone photos of vents, with a quarter, of known mesh.
- Whether a product is listed or what it's made of. A photo measures the opening; it can't prove that. Nominal 1/8 in. mesh sits at the limit, so it will be referred, and a label or receipt should settle it.
- The triage agent on Claude. Its eval and gate run today on the deterministic rules provider; the Claude run needs a key. Triage quality on real referrals needs underwriter decisions to grade against.
- Defensible space and eaves. They have their own skills, contracts and gates, on the same runtime.
