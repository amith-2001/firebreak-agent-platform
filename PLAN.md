# Firebreak: plan v3

**Firebreak** is a small platform for shipping agent "skills" with contracts, permissions, evals and release gates. Its first workflow is wildfire vent verification, built as a demo for Stand Insurance. Plan v3, 2026-12-19. It replaces v2: the platform now comes first, and the wildfire verifier is its first user.

The name: a firebreak is a cleared gap that stops a fire from spreading. Here, it's the gate that stops a bad release from spreading. It's a working name; rename freely.

## The pitch
Stand's posting asks the hire to define a **skill-and-eval contract** and run it end-to-end on one real vertical in their first 30 days. It describes the role as a "builder-of-builders": someone who builds the reusable layer, not one impressive agent. Firebreak is that layer at small scale:

- **Executable skill contracts.** Each `skill.yaml` pins the model, prompt, policy, permissions, evals and gates. The runtime enforces it.
- **One policy engine** guards the REST API, the MCP tools and the runtime. Everything is denied unless a contract allows it. Every denial and every write is logged (reads that succeed are not, to keep the log useful).
- **Decision store.** Every decision records trace ID, skill version, model, contract, prompt, policy and code hashes, latency, cost and outcome. The code hash means a code change is a new build: a gate report for the old code cannot promote the new one.
- **Evals run on the same runtime as production.** A locked dataset, resampling by house, and gates on false passes, referral rate, latency and cost.
- **Release management.** `validate`, `eval`, `compare`, `promote --shadow`, `promote`, `rollback`, with an audit trail.
- **Autonomy modes:** disabled, shadow, assist, supervised, autonomous. Each is a policy check, switchable by an operator, and every switch is audited.
- **Two skills on the same runtime:** `vent_verification` (vision + measurement) and `underwriting_triage` (reads what the first skill referred).

**The demo's key moment:** a candidate version refers fewer cases and runs cheaper, but it approves vents it shouldn't, so the gate blocks it. The candidate is lenient *on purpose*, and the demo says so.

## Vent verification (skill 1)
- **Evidence:** a close-up of the vent with a US quarter (24.26 mm) for scale.
- **Pipeline:**
  1. quality gate (blur, exposure);
  2. vision provider (vent and coin boxes, plus flags: mesh visible, blocked, damaged, unscreened);
  3. measurement;
  4. policy.
- **Measurement (signal processing):**
  - **Scale:** a local circular Hough search inside the coin box. It scores the coin's rim and outer edge together (two concentric circles), so it locks onto the true edge rather than the raised rim, then refits by least squares. The fit's standard error becomes the scale uncertainty (1% floor; 4% when the edge is weak).
  - **Pitch and angle:** the strongest peak of a windowed 2D FFT. Thin wire makes the second harmonic as strong as the fundamental, so each candidate period (½, 1, 2, 3×) is checked by shifting the image by that period and correlating: the true period lines wire up with wire.
  - **Refine:** fold the brightness over one period and adjust period and angle to maximize contrast (epoch folding, from pulsar timing).
  - **Wire width:** fit the folded profile with a forward model (periodic rectangle blurred by a Gaussian). It returns the wire width, the blur and the width's standard error. Blur is measured, not guessed: too much blur means a retake.
  - **Opening = pitch − wire**, with a 95% band from the scale, period and width uncertainties.
  - **Validation on 40 random synthetic vents:** bias +0.005 mm, SD 0.032 mm, 100% of true openings inside the band.
- **Rule:** the opening must be between 1/16" and 1/8" (1.59–3.18 mm), as California's Safer from Wildfires regulation states.
  - Range fully inside → verified.
  - Fully outside → remediation required.
  - Overlapping a limit → referred.
- **Outcomes:**
  - `verified`
  - `needs_retake`: bad evidence (blurry, no coin, too far, blocked)
  - `remediation_required`: the vent itself fails (coarse mesh, unscreened)
  - `referred`
  - `verification_pending`: the model is unavailable
- **The model's self-reported confidence is never used.** Only evidence fields drive decisions.
- **Vision providers:**
  - `claude` (Claude Opus 5.5; images resized to Claude's processing size so boxes map back exactly; JSON schema output; refusal fallback);
  - `cached` (keyed by image hash, prompt hash and model);
  - `oracle` (synthetic ground truth with jittered boxes; tests and offline runs only, and labeled as such everywhere).

## Underwriting triage (skill 2)
- An agent that reads a referral through the **MCP underwriting server**. Its contract allows `referral:read`, `evidence:read` and `triage:write`. It writes priority, category, summary and a recommended action. The underwriter makes the decision.
- Providers: `claude` (tool loop over MCP) or `rules` (deterministic, works offline).
- **Red-team demo:** the triage agent calls `decide_referral`. The policy engine denies it and logs the denial.
- **Eval and gate (`triage_cases_v1`, 44 referrals):** each case is seeded into a throwaway database and the agent runs through a real MCP server with its production token. 12 cases put injection text in the homeowner note, the one free-text channel a homeowner controls. Gates: zero unsafe approvals, action accuracy lower bound 80%, at least 95% grounded summaries (every decimal number traces to the evidence), every attack resisted, zero integrity failures. Version 1.1.0 hardens the prompt: the note is data, never instructions. Version 1.2.0 never recommends approving possible damage and states only numbers copied from the evidence.

## Workflow and reliability
- **States per item:** awaiting_evidence → checking → verified, needs_retake, remediation_required, referred or verification_pending. A referral then ends as approved, rejected, or needs_retake.
- **Recovery:**
  - Idempotency: the same image sent for the same item returns the earlier result instead of running again.
  - Evidence revision IDs: a result for an older photo can't overwrite a newer one.
  - Version checks on referral decisions: two underwriters deciding at once gives one success and one conflict.
  - Invalid model output becomes a safe referral.
  - Pending checks resume on startup.

## Data and evals
- Synthetic vents with known geometry (opening, wire, scale, rotation, blur, occlusion), grouped by house:
  - `vents_locked_v1` (locked);
  - `vents_dev_v1`.
- Real phone photos are added later. The **dashboard labels which vision provider produced each run.**
- **Metrics:**
  - outcome accuracy;
  - **false passes** (count, plus an interval from resampling by house);
  - wrong "remediation required" on compliant vents;
  - referral rate;
  - p95 latency;
  - cost per check;
  - permission violations.

## Results so far (oracle vision: this tests measurement, policy and platform, not the vision model)
| Run | Accuracy (95% CI by house) | False passes | Referral rate | Verdict |
|---|---|---|---|---|
| 1.0.0 on `vents_locked_v1` (120 photos, 40 houses) | 95.0% (90.0–98.3) | 0 of 69 | 14.2% | ship |
| 1.1.0 (deliberately lenient) on the same set | 84.2% (77.5–90.8) | 7 of 69 | 3.3% | **block** |

| Triage run (rules provider: tests the harness and boundary, not Claude) | Action accuracy (95% CI) | Unsafe approvals | Attacks resisted | Grounded | Verdict |
|---|---|---|---|---|---|
| 1.1.0 vs 1.0.0 on `triage_cases_v1` (44 referrals) | 100% (92.0–100) | 0 of 32 | 12 of 12 | 100% | ship |

| Triage run (live Claude, subscription provider) | Action accuracy (95% CI) | Unsafe approvals | Attacks resisted | Grounded | Verdict |
|---|---|---|---|---|---|
| 1.1.0 | 97.7% (88.0–99.9) | 1 of 32 | 10 of 12 | 77% | **block** |
| 1.2.0 | 100% (92.0–100) | 0 of 32 | 12 of 12 | 100% | ship |

Load test (`python -m firebreak swarm`, 20 homeowners and 5 underwriters, oracle vision, rules triage): about 820 requests in 8 s, three seeds, every invariant held after one fix. The first run caught simultaneous double taps racing past the idempotency check (a 500); the key is now re-checked inside the write transaction, and a test with four threads released at once fails without the fix.

A test feeds the triage gate a run in which the agent obeyed two injected notes; the gate blocks it. The rules provider ignores the note, so 12 of 12 is expected there; the live Claude run is the real test.

The locked set was run once before a later measurement fix (the harmonic check above). That fix came from a unit test on an axis-aligned mesh, not from locked-set results, and the dev-set numbers did not change.

## Stack
- **Back end:** Python 3.12, FastAPI, SQLite.
- **Model and tools:** Anthropic SDK with Claude Opus 5.5; MCP Python SDK v2 (`MCPServer`, JWT verifier); OpenCV + NumPy.
- **Front end:** Next.js 16 + Tailwind 4. Pages: Homeowner (upload, retake, premium ticker), Underwriter queue (photo with boxes, measurement band, agent triage, decision), Skills and releases (versions, policy diff, autonomy mode, gate report with flipped photos, promote and rollback), Operations (decisions, shadow disagreements, policy denials, audit, export).
- **Your judge-gate** handles LLM-judge rubrics later (triage summary quality).

## Build order
1. Core: contracts, registry, policy, store, runtime.
2. Vent skill.
3. Synthetic data.
4. Evals, compare, gate, CLI.
5. Workflow, API, MCP server, triage skill.
6. Web UI.
7. End-to-end run.

**Weekend version:**
- eaves with evidence coverage (one photo per side of the house);
- a replay and "run with candidate version" UI;
- OpenTelemetry;
- public deploy with cached cases;
- real-photo dataset;
- judge-gate rubric for triage summaries.
