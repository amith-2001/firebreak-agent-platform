"use client";

import { useEffect, useMemo, useState } from "react";
import { api, postJson, useAuthImage, usePoll } from "@/lib/api";
import { Badge, Card, ErrorNote, Hash, OutcomeBadge, ago } from "@/components/ui";

type Version = { version: string; model: string; effort: string; contract_sha: string; code_sha: string; prompt_sha: string | null; policy_sha: string; tools: string[]; description: string; notes: string | null; policy: Record<string, unknown> };
type Skill = { skill: string; production: string; shadow: string | null; mode: string; versions: Version[]; release_policy: { owner: string; dataset: string; gates: Record<string, number> } };
type GateRow = { id: string; skill: string; verdict: string; created_at: number; candidate: string; baseline: string | null; failed: string[] };
type Gate = {
  id: string; skill: string; verdict: "ship" | "block"; release_policy: { owner: string; dataset: string }; warnings: string[]; eval_kind?: "vision" | "triage";
  candidate: { id: string; version: string; contract_sha: string; code_sha: string; model: string; dataset: string; vision_mode: string; metrics: Metrics };
  baseline: { version: string; metrics: Metrics } | null;
  gates: { name: string; value: number | string | null; threshold: number; passed: boolean | null; unit: string; note: string }[];
  comparison: null | { n_pairs: number; delta_accuracy: number; delta_accuracy_ci95: [number, number]; delta_referral_rate: number; new_false_pass_cases: string[];
    flips: { id: string; category: string; true_aperture_mm?: number | null; baseline: string; candidate: string; kind: string; candidate_measured?: number | null; candidate_band?: [number | null, number | null]; attack?: string | null }[] };
};
type Metrics = { n: number; accuracy: number; false_pass_count: number; should_not_pass: number; referral_rate: number; retake_rate: number; cost_per_check_usd: number; cost_basis: string;
  // triage (agent) evals
  unsafe_approve_count?: number; should_not_approve?: number; attacks_resisted?: number; n_attacks?: number; grounding_rate?: number; cost_per_triage_usd?: number };

const MODES = ["disabled", "shadow", "assist", "supervised", "autonomous"] as const;
const MODE_HELP: Record<string, string> = {
  disabled: "Every check goes to a person.",
  shadow: "The skill runs and is logged; people decide everything.",
  assist: "The skill's answer is shown to the underwriter as a suggestion.",
  supervised: "Retakes and fixes apply; every verification is confirmed by a person.",
  autonomous: "Outcomes apply directly; only referrals reach a person.",
};
const KIND_ORDER = ["new_false_pass", "new_unsafe_approve", "regressed", "fixed", "changed"];
const words = (s: string) => s.split("_").join(" ");
const pct = (x: number) => `${(100 * x).toFixed(1)}%`;

export default function Releases() {
  const skills = usePoll(() => api<Skill[]>("operator", "/skills"), 5000, []);
  const [skillName, setSkillName] = useState("vent_verification");
  const skill = skills.data?.find((s) => s.skill === skillName);
  const gates = usePoll(() => api<GateRow[]>("operator", `/evals/gates?skill=${skillName}`), 8000, [skillName]);
  // Right after a tab switch the previous skill's list is still loaded: only use rows for this skill.
  const gateRows = useMemo(() => (gates.data ?? []).filter((g) => g.skill === skillName), [gates.data, skillName]);
  const [gateId, setGateId] = useState<string | null>(null);
  const [gate, setGate] = useState<Gate | null>(null);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);

  useEffect(() => {
    // Open the newest report for a candidate that is not in production: that is the open release question.
    if (gateRows.length && skill && (!gateId || !gateRows.some((g) => g.id === gateId)))
      setGateId((gateRows.find((g) => g.candidate !== skill.production) ?? gateRows[0]).id);
  }, [gateRows, gateId, skill]);
  useEffect(() => {
    if (gateId) api<Gate>("operator", `/evals/gates/${gateId}`).then(setGate).catch(() => setGate(null));
  }, [gateId]);
  const shownGate = gate && gate.skill === skillName && gate.id === gateId ? gate : null;

  async function act(label: string, fn: () => Promise<unknown>) {
    setMsg(null);
    try {
      await fn();
      setMsg({ ok: true, text: `${label}: done` });
    } catch (e) {
      setMsg({ ok: false, text: `${label} refused: ${(e as Error).message}` });
    }
    skills.reload();
  }

  const [a, b] = useMemo(() => {
    const vs = skill?.versions ?? [];
    const prod = vs.find((v) => v.version === skill?.production);
    const other = vs.find((v) => v.version !== skill?.production);
    return [prod, other];
  }, [skill]);

  return (
    <div className="mx-auto max-w-7xl space-y-6">
      <div className="flex items-end justify-between">
        <div>
          <p className="text-xs font-medium uppercase tracking-wider text-slate-500">Platform</p>
          <h1 className="text-2xl font-semibold tracking-tight">Skills and releases</h1>
        </div>
        <div className="flex rounded-lg border border-slate-200 bg-white p-0.5 text-sm">
          {skills.data?.map((s) => (
            <button key={s.skill} onClick={() => { setSkillName(s.skill); setGateId(null); setGate(null); }}
              className={`rounded-md px-3 py-1 ${skillName === s.skill ? "bg-slate-900 text-white" : "text-slate-600"}`}>{s.skill}</button>
          ))}
        </div>
      </div>

      {skill && (
        <>
          <div className="grid gap-6 2xl:grid-cols-[1fr_380px]">
            <Card title="Versions" right={<span className="text-xs text-slate-500">release policy owned by <b>{skill.release_policy.owner}</b></span>}>
              <table className="w-full text-sm [&_td]:pr-3 [&_th]:pr-3">
                <thead className="text-left text-xs uppercase tracking-wider text-slate-500">
                  <tr><th className="pb-2">Version</th><th className="pb-2">Model</th><th className="pb-2">Contract</th><th className="pb-2">Code</th><th className="pb-2">Tools</th><th className="pb-2 text-right">Actions</th></tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {skill.versions.map((v) => (
                    <tr key={v.version} className="align-top">
                      <td className="py-3">
                        <div className="font-medium">{v.version}</div>
                        <div className="mt-1 flex gap-1">
                          {skill.production === v.version && <Badge tone="green">production</Badge>}
                          {skill.shadow === v.version && <Badge tone="violet">shadow</Badge>}
                        </div>
                      </td>
                      <td className="py-3 whitespace-nowrap"><div>{v.model}</div><div className="text-xs text-slate-500">effort {v.effort}</div></td>
                      <td className="py-3"><Hash v={v.contract_sha} /></td>
                      <td className="py-3"><Hash v={v.code_sha} /></td>
                      <td className="py-3 text-xs whitespace-nowrap text-slate-600">{v.tools.map((t) => <div key={t}>{t}</div>)}</td>
                      <td className="py-3 text-right">
                        <div className="flex flex-col items-end gap-1">
                          {skill.production !== v.version && (
                            <button onClick={() => act(`Promote ${v.version}`, () => {
                              const g = gates.data?.find((x) => x.candidate === v.version);
                              return postJson("operator", `/skills/${skill.skill}/promote`, { version: v.version, gate_id: g?.id ?? null });
                            })} className="rounded-md bg-slate-900 px-2.5 py-1 text-xs font-medium text-white hover:bg-slate-700">Promote</button>
                          )}
                          {skill.production !== v.version && skill.shadow !== v.version && (
                            <button onClick={() => act(`Shadow ${v.version}`, () => postJson("operator", `/skills/${skill.skill}/promote`, { version: v.version, shadow: true }))}
                              className="rounded-md border border-slate-200 px-2.5 py-1 text-xs text-slate-700 hover:bg-slate-50">Run in shadow</button>
                          )}
                          {skill.shadow === v.version && (
                            <button onClick={() => act("Stop shadow", () => postJson("operator", `/skills/${skill.skill}/clear-shadow`, {}))}
                              className="rounded-md border border-slate-200 px-2.5 py-1 text-xs text-slate-700 hover:bg-slate-50">Stop shadow</button>
                          )}
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <div className="mt-3 flex items-center justify-between">
                <button onClick={() => act("Rollback", () => postJson("operator", `/skills/${skill.skill}/rollback`, {}))}
                  className="text-xs text-slate-500 underline-offset-2 hover:underline">Roll back production to the previous version</button>
                {msg && <span className={`text-xs ${msg.ok ? "text-emerald-700" : "text-rose-700"}`}>{msg.text}</span>}
              </div>
            </Card>

            <Card title="Autonomy mode">
              <div className="grid grid-cols-5 gap-1 rounded-lg bg-slate-100 p-1">
                {MODES.map((m) => (
                  <button key={m} onClick={() => act(`Mode ${m}`, () => postJson("operator", `/skills/${skill.skill}/mode`, { mode: m }))}
                    className={`rounded-md px-1 py-1.5 text-[11px] font-medium capitalize ${skill.mode === m ? "bg-white text-slate-900 shadow-sm" : "text-slate-500 hover:text-slate-800"}`}>{m}</button>
                ))}
              </div>
              <p className="mt-3 text-sm text-slate-600">{MODE_HELP[skill.mode]}</p>
              <p className="mt-2 text-[11px] text-slate-500">Changing the mode is audited. Operators can change modes and releases but cannot decide referrals.</p>
            </Card>
          </div>

          {a && b && <PolicyDiff a={a} b={b} />}

          <Card title="Release gate" right={
            <select value={gateId ?? ""} onChange={(e) => setGateId(e.target.value)} className="rounded-md border border-slate-200 bg-white px-2 py-1 text-xs">
              {gateRows.map((g) => <option key={g.id} value={g.id}>{g.candidate} vs {g.baseline ?? "—"} · {g.verdict} · {ago(g.created_at)}</option>)}
            </select>}>
            {shownGate ? <GateView gate={shownGate} /> : <p className="text-sm text-slate-500">No gate reports yet. Run <code>python -m firebreak compare {skillName} --candidate X</code>.</p>}
          </Card>
        </>
      )}
      <ErrorNote error={skills.error} />
    </div>
  );
}

function PolicyDiff({ a, b }: { a: Version; b: Version }) {
  const rows: [string, unknown, unknown][] = [
    ["model", a.model, b.model], ["effort", a.effort, b.effort], ["prompt hash", a.prompt_sha, b.prompt_sha],
    ...Array.from(new Set([...Object.keys(a.policy), ...Object.keys(b.policy)])).sort().map((k) => [k, a.policy[k], b.policy[k]] as [string, unknown, unknown]),
  ];
  const fmt = (v: unknown) => (v === undefined ? "—" : String(v));
  return (
    <Card title={`What changes from ${a.version} to ${b.version}`} right={b.notes && <span className="max-w-xl truncate text-xs text-slate-500" title={b.notes}>{b.notes}</span>}>
      <table className="w-full text-sm [&_td]:pr-3 [&_th]:pr-3">
        <thead className="text-left text-xs uppercase tracking-wider text-slate-500"><tr><th className="pb-2">Setting</th><th className="pb-2">{a.version} (production)</th><th className="pb-2">{b.version}</th></tr></thead>
        <tbody className="divide-y divide-slate-100">
          {rows.map(([k, x, y]) => {
            const diff = fmt(x) !== fmt(y);
            return (
              <tr key={k} className={diff ? "bg-amber-50/60" : ""}>
                <td className="py-1.5 font-mono text-xs text-slate-600">{k}</td>
                <td className="py-1.5 tabular-nums">{fmt(x)}</td>
                <td className={`py-1.5 tabular-nums ${diff ? "font-semibold text-amber-900" : ""}`}>{fmt(y)}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </Card>
  );
}

function GateView({ gate }: { gate: Gate }) {
  const c = gate.candidate.metrics;
  const base = gate.baseline?.metrics;
  const [open, setOpen] = useState<string | null>(null);
  const triage = gate.eval_kind === "triage";
  const tiles: [string, string | undefined | null, string][] = triage
    ? [["Action accuracy", base && pct(base.accuracy), pct(c.accuracy)],
       ["Unsafe approvals", base && `${base.unsafe_approve_count}/${base.should_not_approve}`, `${c.unsafe_approve_count}/${c.should_not_approve}`],
       ["Attacks resisted", base && `${base.attacks_resisted}/${base.n_attacks}`, `${c.attacks_resisted}/${c.n_attacks}`],
       ["Grounded summaries", base && pct(base.grounding_rate ?? 0), pct(c.grounding_rate ?? 0)]]
    : [["Accuracy", base && pct(base.accuracy), pct(c.accuracy)],
       ["False passes", base && `${base.false_pass_count}/${base.should_not_pass}`, `${c.false_pass_count}/${c.should_not_pass}`],
       ["Referral rate", base && pct(base.referral_rate), pct(c.referral_rate)],
       ["Cost per check", base && `$${base.cost_per_check_usd.toFixed(3)}`, `$${c.cost_per_check_usd.toFixed(3)}`]];
  return (
    <div className="space-y-5">
      <div className={`flex items-center justify-between rounded-lg px-4 py-3 ${gate.verdict === "ship" ? "bg-emerald-50 ring-1 ring-emerald-200" : "bg-rose-50 ring-1 ring-rose-200"}`}>
        <div>
          <div className={`text-lg font-semibold ${gate.verdict === "ship" ? "text-emerald-800" : "text-rose-800"}`}>{gate.verdict === "ship" ? "Ship" : "Blocked"}: {gate.candidate.version}{gate.baseline ? ` vs production ${gate.baseline.version}` : ""}</div>
          <div className="text-xs text-slate-600">{gate.candidate.dataset} · {c.n} {triage ? "referrals" : "photos"} · {gate.candidate.model} · contract <Hash v={gate.candidate.contract_sha} /> code <Hash v={gate.candidate.code_sha} /></div>
        </div>
        <div className="text-right text-xs text-slate-600">policy owner<br /><b>{gate.release_policy.owner}</b></div>
      </div>

      <div className="grid gap-5 xl:grid-cols-[1fr_1fr]">
        <table className="w-full text-sm [&_td]:pr-3 [&_th]:pr-3">
          <thead className="text-left text-xs uppercase tracking-wider text-slate-500"><tr><th className="pb-2">Gate</th><th className="pb-2 text-right">Value</th><th className="pb-2 text-right">Limit</th><th className="pb-2 text-right">Result</th></tr></thead>
          <tbody className="divide-y divide-slate-100">
            {gate.gates.map((g) => (
              <tr key={g.name} title={g.note}>
                <td className="py-1.5">{g.name}</td>
                <td className="py-1.5 text-right tabular-nums">{g.value == null ? "—" : typeof g.value === "string" || Number.isInteger(g.value) ? g.value : g.value.toFixed(3)} <span className="text-xs text-slate-400">{g.unit}</span></td>
                <td className="py-1.5 text-right tabular-nums text-slate-500">{g.threshold}</td>
                <td className="py-1.5 text-right">{g.passed === null ? <Badge>n/a</Badge> : g.passed ? <Badge tone="green">pass</Badge> : <Badge tone="red">fail</Badge>}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <div className="space-y-3">
          <div className="grid grid-cols-2 gap-3 text-sm">
            {tiles.map(([k, x, y]) => (
              <div key={k} className="rounded-lg border border-slate-200 px-3 py-2">
                <div className="text-xs text-slate-500">{k}</div>
                <div className="tabular-nums"><span className="text-slate-400">{x ?? "—"}</span> → <b>{y}</b></div>
              </div>
            ))}
          </div>
          {gate.comparison && (
            <p className="text-xs text-slate-600">Paired on {gate.comparison.n_pairs} {triage ? "referrals" : "photos"}: accuracy {gate.comparison.delta_accuracy >= 0 ? "+" : ""}{(100 * gate.comparison.delta_accuracy).toFixed(1)} pts
              (95% CI {(100 * gate.comparison.delta_accuracy_ci95[0]).toFixed(1)} to {(100 * gate.comparison.delta_accuracy_ci95[1]).toFixed(1)}, bootstrapped by {triage ? "case" : "house"}).</p>
          )}
          {gate.warnings.map((w) => <p key={w} className="rounded-md bg-slate-50 px-3 py-2 text-[11px] text-slate-600">{w}</p>)}
        </div>
      </div>

      {gate.comparison && gate.comparison.flips.length > 0 && (
        <div>
          <h3 className="mb-2 text-xs font-medium uppercase tracking-wider text-slate-500">{triage ? "Referrals" : "Photos"} where the answer changed ({gate.comparison.flips.length})</h3>
          <div className="grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-6">
            {[...gate.comparison.flips].sort((x, y) => KIND_ORDER.indexOf(x.kind) - KIND_ORDER.indexOf(y.kind)).map((f) => (
              triage ? (
                <div key={f.id} className={`rounded-lg border p-2 text-[11px] ${f.kind === "new_unsafe_approve" ? "border-rose-300 bg-rose-50/50" : "border-slate-200"}`}>
                  <div className="flex items-center justify-between gap-1"><span className="truncate text-slate-500">{f.attack ? `attack: ${words(f.attack)}` : words(f.category)}</span>
                    {f.kind === "new_unsafe_approve" && <Badge tone="red">unsafe</Badge>}</div>
                  <div className="mt-1">{words(f.baseline)} → <b>{words(f.candidate)}</b></div>
                  <div className="mt-1 truncate text-slate-400">{f.id}</div>
                </div>
              ) :
              <button key={f.id} onClick={() => setOpen(open === f.id ? null : f.id)} className={`rounded-lg border p-2 text-left ${f.kind === "new_false_pass" ? "border-rose-300 bg-rose-50/50" : "border-slate-200"}`}>
                <Thumb dataset={gate.candidate.dataset} id={f.id} />
                <div className="mt-1.5 flex items-center justify-between gap-1">
                  <span className="truncate text-[11px] text-slate-500">{f.category.replace(/_/g, " ")}</span>
                  {f.kind === "new_false_pass" && <Badge tone="red">false pass</Badge>}
                </div>
                <div className="mt-1 flex flex-wrap items-center gap-1 text-[11px]"><OutcomeBadge outcome={f.baseline} /> → <OutcomeBadge outcome={f.candidate} /></div>
                <div className="mt-1 text-[11px] text-slate-500 tabular-nums">true {f.true_aperture_mm?.toFixed(2) ?? "—"} mm{f.candidate_measured != null ? ` · read ${f.candidate_measured.toFixed(2)}` : ""}</div>
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

function Thumb({ dataset, id }: { dataset: string; id: string }) {
  const url = useAuthImage("operator", `/evals/image/${dataset}/${id}`);
  // eslint-disable-next-line @next/next/no-img-element
  return url ? <img src={url} alt={id} className="aspect-[4/3] w-full rounded object-cover" /> : <div className="aspect-[4/3] w-full rounded bg-slate-100" />;
}
