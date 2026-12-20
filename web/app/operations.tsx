"use client";

import { useMemo } from "react";
import { api, getSession, API, usePoll } from "@/lib/api";
import { Badge, Card, ErrorNote, OutcomeBadge, Stat, ago, short } from "@/components/ui";

type Decision = { id: string; trace_id: string; kind: string; skill: string; skill_version: string; model: string; mode: string | null; case_id: string | null;
  evidence_id: string | null; outcome: string | null; status: string; provider: string | null; latency_ms: number | null; cost_usd: number | null; cost_basis: string | null; created_at: number };
type Stats = { by_version: Record<string, { n: number; outcomes: Record<string, number>; cost: number; fallbacks: number; p95_latency_ms: number | null }>; open_referrals: number; policy_denials: number };
type PolicyRow = { id: number; subject: string; kind: string; action: string; resource: string; allowed: number; reason: string; via: string; created_at: number };
type AuditRow = { id: number; actor: string; action: string; target: string; detail: string | null; created_at: number };

export default function Operations() {
  const stats = usePoll(() => api<Stats>("operator", "/stats"), 3000, []);
  const decisions = usePoll(() => api<Decision[]>("operator", "/decisions?limit=200"), 3000, []);
  const policy = usePoll(() => api<PolicyRow[]>("operator", "/policy-log?limit=200"), 3000, []);
  const audit = usePoll(() => api<AuditRow[]>("operator", "/audit?limit=15"), 5000, []);

  const live = (decisions.data ?? []).filter((d) => d.kind !== "eval");
  const denials = (policy.data ?? []).filter((p) => !p.allowed);
  const shadow = useMemo(() => {
    const byEv = new Map<string, { live?: Decision; shadow?: Decision }>();
    for (const d of decisions.data ?? []) {
      if (!d.evidence_id || (d.kind !== "live" && d.kind !== "shadow") || d.skill !== "vent_verification") continue;
      const e = byEv.get(d.evidence_id) ?? {};
      e[d.kind as "live" | "shadow"] = d;
      byEv.set(d.evidence_id, e);
    }
    const pairs = [...byEv.values()].filter((p) => p.live && p.shadow) as { live: Decision; shadow: Decision }[];
    return { n: pairs.length, disagree: pairs.filter((p) => p.live.outcome !== p.shadow.outcome) };
  }, [decisions.data]);

  async function exportDecisions() {
    const { token } = await getSession("operator");
    const r = await fetch(`${API}/export/human-decisions.jsonl`, { headers: { Authorization: `Bearer ${token}` } });
    const url = URL.createObjectURL(await r.blob());
    const a = Object.assign(document.createElement("a"), { href: url, download: "human-decisions.jsonl" });
    a.click();
    URL.revokeObjectURL(url);
  }

  const versions = Object.entries(stats.data?.by_version ?? {});
  return (
    <div className="mx-auto max-w-7xl space-y-6">
      <div className="flex items-end justify-between">
        <div>
          <p className="text-xs font-medium uppercase tracking-wider text-slate-500">Operations</p>
          <h1 className="text-2xl font-semibold tracking-tight">Decisions, policy and audit</h1>
        </div>
        <button onClick={exportDecisions} className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm text-slate-700 hover:bg-slate-50">Export human decisions (JSONL)</button>
      </div>

      <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
        <Stat label="Open referrals" value={stats.data?.open_referrals ?? "—"} sub="waiting for an underwriter" />
        <Stat label="Policy denials" value={stats.data?.policy_denials ?? "—"} sub="REST, MCP and runtime" tone={stats.data?.policy_denials ? "bad" : undefined} />
        <Stat label="Live decisions" value={live.filter((d) => d.kind === "live").length} sub="recorded with contract and code hash" />
        <Stat label="Shadow disagreements" value={`${shadow.disagree.length}/${shadow.n}`} sub="production vs shadow on the same photo" tone={shadow.disagree.length ? "bad" : "good"} />
      </div>

      <div className="grid gap-6 xl:grid-cols-2">
        <Card title="By skill version (live and shadow)">
          <table className="w-full text-sm [&_td]:pr-3 [&_th]:pr-3">
            <thead className="text-left text-xs uppercase tracking-wider text-slate-500"><tr><th className="pb-2">Version</th><th className="pb-2 text-right">Runs</th><th className="pb-2">Outcomes</th><th className="pb-2 text-right">p95</th><th className="pb-2 text-right">Fallbacks</th></tr></thead>
            <tbody className="divide-y divide-slate-100">
              {versions.map(([k, v]) => (
                <tr key={k} className="align-top">
                  <td className="py-2 font-mono text-xs">{k}</td>
                  <td className="py-2 text-right tabular-nums">{v.n}</td>
                  <td className="py-2"><div className="flex flex-wrap gap-1">{Object.entries(v.outcomes).map(([o, n]) => <span key={o} className="inline-flex items-center gap-1"><OutcomeBadge outcome={o} /><span className="text-xs text-slate-500">{n}</span></span>)}</div></td>
                  <td className="py-2 text-right tabular-nums">{v.p95_latency_ms ? `${Math.round(v.p95_latency_ms)} ms` : "—"}</td>
                  <td className="py-2 text-right tabular-nums">{v.fallbacks}</td>
                </tr>
              ))}
              {!versions.length && <tr><td colSpan={5} className="py-4 text-sm text-slate-500">No live traffic yet.</td></tr>}
            </tbody>
          </table>
        </Card>

        <Card title="Where shadow disagrees with production">
          {shadow.disagree.length ? (
            <ul className="divide-y divide-slate-100 text-sm">
              {shadow.disagree.slice(0, 8).map((p) => (
                <li key={p.live.id} className="flex items-center justify-between py-2">
                  <span className="text-xs text-slate-500">case {short(p.live.case_id)} · {ago(p.live.created_at)}</span>
                  <span className="flex items-center gap-1 text-xs"><span className="text-slate-400">{p.live.skill_version}</span><OutcomeBadge outcome={p.live.outcome} /> vs <span className="text-slate-400">{p.shadow.skill_version}</span><OutcomeBadge outcome={p.shadow.outcome} /></span>
                </li>
              ))}
            </ul>
          ) : <p className="text-sm text-slate-500">{shadow.n ? "Shadow agrees with production on every photo so far." : "No shadow version running, or no traffic yet."}</p>}
        </Card>
      </div>

      <Card title="Recent decisions">
        <div className="-mx-5 -my-5 overflow-x-auto">
          <table className="w-full text-sm [&_td]:pr-3 [&_th]:pr-3">
            <thead className="bg-slate-50 text-left text-xs uppercase tracking-wider text-slate-500">
              <tr><th className="px-5 py-2">When</th><th className="py-2">Kind</th><th className="py-2">Skill</th><th className="py-2">Mode</th><th className="py-2">Outcome</th><th className="py-2">Status</th><th className="py-2">Provider</th><th className="py-2 text-right">Latency</th><th className="px-5 py-2 text-right">Cost</th></tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {live.slice(0, 25).map((d) => (
                <tr key={d.id}>
                  <td className="px-5 py-2 text-xs text-slate-500">{ago(d.created_at)}</td>
                  <td className="py-2"><Badge tone={d.kind === "shadow" ? "violet" : "gray"}>{d.kind}</Badge></td>
                  <td className="py-2 font-mono text-xs">{d.skill}@{d.skill_version}</td>
                  <td className="py-2 text-xs">{d.mode}</td>
                  <td className="py-2"><OutcomeBadge outcome={d.outcome} /></td>
                  <td className="py-2">{d.status === "ok" ? <Badge tone="green">ok</Badge> : <Badge tone="amber">{d.status}</Badge>}</td>
                  <td className="py-2 text-xs text-slate-600">{d.provider}</td>
                  <td className="py-2 text-right tabular-nums text-xs">{d.latency_ms ? `${Math.round(d.latency_ms)} ms` : "—"}</td>
                  <td className="px-5 py-2 text-right tabular-nums text-xs" title={d.cost_basis ?? ""}>{d.cost_usd != null ? `$${d.cost_usd.toFixed(3)}` : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>

      <div className="grid gap-6 xl:grid-cols-2">
        <Card title="Policy denials" right={<span className="text-xs text-slate-500">one policy engine for REST, MCP and the skill runtime</span>}>
          <ul className="divide-y divide-slate-100 text-sm">
            {denials.slice(0, 10).map((p) => (
              <li key={p.id} className="py-2">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-mono text-xs">{p.kind}:{p.subject.slice(0, 28)}</span>
                  <span className="flex items-center gap-1"><Badge tone="red">{p.action}</Badge><Badge tone="blue">{p.via}</Badge></span>
                </div>
                <div className="mt-0.5 text-xs text-slate-500">{p.reason} · {ago(p.created_at)}</div>
              </li>
            ))}
            {!denials.length && <li className="py-2 text-sm text-slate-500">No denials yet. Run <code>python -m firebreak redteam</code>.</li>}
          </ul>
        </Card>
        <Card title="Audit log">
          <ul className="divide-y divide-slate-100 text-sm">
            {audit.data?.map((a) => (
              <li key={a.id} className="flex items-center justify-between gap-2 py-2">
                <span><b className="font-medium">{a.action.replace(/_/g, " ")}</b> <span className="font-mono text-xs text-slate-600">{a.target}</span></span>
                <span className="text-xs text-slate-500">{a.actor} · {ago(a.created_at)}</span>
              </li>
            ))}
          </ul>
        </Card>
      </div>
      <ErrorNote error={stats.error ?? decisions.error} />
    </div>
  );
}
