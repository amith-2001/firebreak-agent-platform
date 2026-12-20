"use client";

import { useEffect, useState } from "react";
import { ApiError, api, postJson, useAuthImage, usePoll } from "@/lib/api";
import { ApertureBand, Box, EvidenceImage, Verdict } from "@/components/evidence";
import { Badge, Card, ErrorNote, OutcomeBadge, Tone, ago, short } from "@/components/ui";

type Triage = { priority: string; category: string; summary: string; recommended_action: string; evidence_cited: string[]; by?: string; error?: string };
type Referral = {
  id: string; case_id: string; item_type: string; evidence_id: string; status: string; reason_code: string; reason: string;
  version: number; decided_by: string | null; decision_note: string | null; decided_at: number | null; created_at: number;
  region: Box[]; suggestion: Verdict | null; triage: Triage | null;
};
type Detail = Referral & {
  evidence_detail: {
    revision: number; skill: string | null; model: string | null; outcome: string | null; reason: string | null;
    evidence: Verdict["evidence"]; boxes: Box[] | null; provider: string | null;
    attempts_on_this_item: { outcome: string; created_at: number; revision: number }[];
  };
};

const PRIORITY: Record<string, Tone> = { high: "red", medium: "amber", low: "gray" };

export default function Review() {
  const [status, setStatus] = useState<"open" | "all">("open");
  const list = usePoll(() => api<Referral[]>("underwriter", `/referrals${status === "open" ? "?status=open" : ""}`), 2500, [status]);
  const [sel, setSel] = useState<string | null>(null);
  const [detail, setDetail] = useState<Detail | null>(null);
  const [note, setNote] = useState("");
  const [err, setErr] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!sel && list.data?.length) setSel(list.data[0].id);
  }, [list.data, sel]);

  useEffect(() => {
    if (!sel) return setDetail(null);
    let alive = true;
    const load = () => api<Detail>("underwriter", `/referrals/${sel}`).then((d) => alive && setDetail(d)).catch(setErr);
    load();
    const t = setInterval(load, 2500);
    return () => { alive = false; clearInterval(t); };
  }, [sel]);

  const img = useAuthImage("underwriter", detail ? `/evidence/${detail.evidence_id}/image` : null);

  async function decide(decision: "approve" | "reject" | "request_retake") {
    if (!detail) return;
    setBusy(true);
    setErr(null);
    try {
      await postJson("underwriter", `/referrals/${detail.id}/decision`, { decision, note, expected_version: detail.version });
      setNote("");
      list.reload();
      setDetail(await api<Detail>("underwriter", `/referrals/${detail.id}`));
    } catch (e) {
      setErr(e instanceof ApiError && e.status === 409 ? new Error(`Someone else changed this referral first (${e.message}). Reloaded the latest version.`) : e);
      setDetail(await api<Detail>("underwriter", `/referrals/${detail.id}`));
    } finally {
      setBusy(false);
    }
  }

  const ev = detail?.evidence_detail;
  const m = ev?.evidence?.measurement;
  const t = detail?.triage;

  return (
    <div className="mx-auto max-w-7xl space-y-6">
      <div className="flex items-end justify-between">
        <div>
          <p className="text-xs font-medium uppercase tracking-wider text-slate-500">Underwriter</p>
          <h1 className="text-2xl font-semibold tracking-tight">Referral queue</h1>
        </div>
        <div className="flex rounded-lg border border-slate-200 bg-white p-0.5 text-sm">
          {(["open", "all"] as const).map((s) => (
            <button key={s} onClick={() => { setStatus(s); setSel(null); }}
              className={`rounded-md px-3 py-1 ${status === s ? "bg-slate-900 text-white" : "text-slate-600"}`}>{s === "open" ? "Open" : "All"}</button>
          ))}
        </div>
      </div>

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-[320px_1fr]">
        <Card title={`${list.data?.length ?? 0} referrals`} className="h-fit">
          <ul className="-mx-5 -my-5 divide-y divide-slate-100">
            {list.data?.map((r) => (
              <li key={r.id}>
                <button onClick={() => setSel(r.id)} className={`w-full px-5 py-3 text-left hover:bg-slate-50 ${sel === r.id ? "bg-slate-50 shadow-[inset_3px_0_0_#0f172a]" : ""}`}>
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-sm font-medium">{r.reason_code.replace(/_/g, " ")}</span>
                    {r.status === "open"
                      ? r.triage ? <Badge tone={PRIORITY[r.triage.priority] ?? "gray"}>{r.triage.priority}</Badge> : <Badge tone="blue">triaging</Badge>
                      : <Badge>{r.status.replace(/_/g, " ")}</Badge>}
                  </div>
                  <div className="mt-0.5 text-xs text-slate-500">case {short(r.case_id)} · {r.item_type} · {ago(r.created_at)}</div>
                </button>
              </li>
            ))}
            {list.data?.length === 0 && <li className="px-5 py-6 text-sm text-slate-500">Queue is empty.</li>}
          </ul>
          <ErrorNote error={list.error} />
        </Card>

        {detail ? (
          <div className="space-y-6">
            <Card title={<span>Referral {short(detail.id)} <span className="font-normal text-slate-400">· v{detail.version}</span></span>}
              right={<div className="flex items-center gap-2"><Badge>{detail.status}</Badge>{ev?.skill && <code className="text-[11px] text-slate-500">{ev.skill}</code>}</div>}>
              <div className="grid gap-5 xl:grid-cols-[1.3fr_1fr]">
                <EvidenceImage src={img} boxes={ev?.boxes ?? detail.region} outcome="referred" />
                <div className="space-y-4">
                  <div>
                    <div className="text-xs font-medium uppercase tracking-wider text-slate-500">Why it was referred</div>
                    <p className="mt-1 text-sm text-slate-800">{detail.reason}</p>
                    {detail.suggestion && <p className="mt-1 text-xs text-slate-500">Skill outcome: <OutcomeBadge outcome={detail.suggestion.outcome} /> ({detail.suggestion.reason_code.replace(/_/g, " ")})</p>}
                  </div>
                  <dl className="grid grid-cols-2 gap-x-4 gap-y-2 text-sm">
                    <dt className="text-slate-500">Photo</dt><dd>revision {ev?.revision}</dd>
                    <dt className="text-slate-500">Scale</dt><dd>{ev?.evidence?.scale_reference ?? "—"}</dd>
                    <dt className="text-slate-500">Quality</dt><dd>{ev?.evidence?.image_quality ?? "—"}{ev?.evidence?.quality_issues?.length ? ` (${ev.evidence.quality_issues.join(", ")})` : ""}</dd>
                    <dt className="text-slate-500">Model</dt><dd className="truncate">{ev?.model} <span className="text-slate-400">({ev?.provider})</span></dd>
                    <dt className="text-slate-500">History</dt>
                    <dd className="flex flex-wrap gap-1">{ev?.attempts_on_this_item.map((a, i) => <OutcomeBadge key={i} outcome={a.outcome} />)}</dd>
                  </dl>
                </div>
              </div>
              <div className="mt-5 border-t border-slate-100 pt-4"><ApertureBand m={m} /></div>
            </Card>

            <div className="grid gap-6 xl:grid-cols-2">
              <Card title="Triage agent" right={<span className="text-[11px] text-slate-500">MCP · token: this referral, read + triage only</span>}>
                {t ? (
                  <div className="space-y-3">
                    <div className="flex flex-wrap items-center gap-2">
                      <Badge tone={PRIORITY[t.priority] ?? "gray"}>{t.priority} priority</Badge>
                      <span className="text-sm text-slate-600">recommends</span>
                      <OutcomeBadge outcome={t.recommended_action} />
                    </div>
                    <p className="text-sm leading-relaxed text-slate-800">{t.summary}</p>
                    <div className="flex flex-wrap gap-1">{t.evidence_cited.map((c) => <code key={c} className="rounded bg-slate-100 px-1.5 py-0.5 text-[11px] text-slate-600">{c}</code>)}</div>
                    <p className="text-[11px] text-slate-500">by {t.by}{t.error ? ` · ${t.error}` : ""}. The agent cannot decide: referral:decide is not in its token.</p>
                  </div>
                ) : <p className="text-sm text-slate-500">Triage is running…</p>}
              </Card>

              <Card title="Decision">
                {detail.status === "open" ? (
                  <div className="space-y-3">
                    <textarea value={note} onChange={(e) => setNote(e.target.value)} rows={3} placeholder="Note for the file (kept with the decision)"
                      className="w-full rounded-lg border border-slate-200 px-3 py-2 text-sm outline-none focus:border-slate-400" />
                    <div className="grid grid-cols-3 gap-2">
                      <button disabled={busy} onClick={() => decide("approve")} className="rounded-lg bg-emerald-600 px-3 py-2 text-sm font-medium text-white hover:bg-emerald-700 disabled:opacity-50">Approve</button>
                      <button disabled={busy} onClick={() => decide("request_retake")} className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm font-medium text-slate-800 hover:bg-slate-50 disabled:opacity-50">Request retake</button>
                      <button disabled={busy} onClick={() => decide("reject")} className="rounded-lg bg-rose-600 px-3 py-2 text-sm font-medium text-white hover:bg-rose-700 disabled:opacity-50">Reject</button>
                    </div>
                    <p className="text-[11px] text-slate-500">Saved with what the skill and the agent said, for evals and preference data.</p>
                  </div>
                ) : (
                  <div className="text-sm">
                    <OutcomeBadge outcome={detail.status === "superseded" ? null : detail.status} />
                    <p className="mt-2 text-slate-600">{detail.status === "superseded" ? "A newer photo replaced this one." : `By ${detail.decided_by}${detail.decision_note ? `: “${detail.decision_note}”` : ""}`}</p>
                  </div>
                )}
                <div className="mt-3"><ErrorNote error={err} /></div>
              </Card>
            </div>
          </div>
        ) : (
          <Card><p className="text-sm text-slate-500">Select a referral.</p></Card>
        )}
      </div>
    </div>
  );
}
