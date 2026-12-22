"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { API, ApiError, api, getSession, useAuthImage } from "@/lib/api";
import { ApertureBand, EvidenceImage, Verdict } from "@/components/evidence";
import { Badge, Card, ErrorNote, OUTCOME, OutcomeBadge, Spinner, Ticker, ago, money } from "@/components/ui";

type Attempt = { id: string; revision: number; created_at: number; outcome: string | null; output: Verdict | null };
type Item = {
  item_type: string; state: string; revision: number; current_evidence_id: string | null; discount_rate: number;
  decision: Verdict | null; referral: { id: string; status: string; reason_code: string; decided_by?: string; decision_note?: string } | null;
  attempts: Attempt[];
};
type CaseView = { case: { id: string; label: string; base_premium: number }; items: Item[]; premium: number; discount: number };
type Sample = { name: string; label: string; category: string };

const HEADLINE: Record<string, string> = {
  verified: "Ember-resistant vent verified",
  needs_retake: "We need another photo",
  remediation_required: "This vent needs a fix to qualify",
  referred: "An underwriter is taking a look",
  verification_pending: "This photo hasn't been checked yet",
  checking: "Measuring the mesh…",
  awaiting_evidence: "Add a photo of a foundation or attic vent",
};

export default function Homeowner() {
  const [view, setView] = useState<CaseView | null>(null);
  const [samples, setSamples] = useState<Sample[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  const load = useCallback(async () => {
    const s = await getSession("homeowner");
    try {
      setView(await api<CaseView>("homeowner", `/cases/${s.case_id}`));
    } catch (e) {
      if (e instanceof ApiError && (e.status === 404 || e.status === 403 || e.status === 401)) {
        await getSession("homeowner", { fresh: true });
        setView(await api<CaseView>("homeowner", `/cases/${(await getSession("homeowner")).case_id}`));
      } else throw e;
    }
  }, []);

  useEffect(() => {
    load().catch(setError);
    fetch(`${API}/demo/samples`).then((r) => r.json()).then(setSamples).catch(() => {});
  }, [load]);

  const item = view?.items.find((i) => i.item_type === "vents");
  const checking = item?.state === "checking";

  useEffect(() => {
    if (!checking && item?.state !== "verification_pending" && item?.state !== "referred") return;
    const t = setInterval(() => load().catch(setError), checking ? 400 : 2000);
    return () => clearInterval(t);
  }, [checking, item?.state, load]);

  async function submit(body: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await body();
      await load();
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  }
  const key = () => crypto.randomUUID();
  const sendSample = (name: string) =>
    submit(() => api("homeowner", `/cases/${view!.case.id}/items/vents/sample/${name}`, { method: "POST", headers: { "Idempotency-Key": key() } }));
  const sendFile = (f: File) => {
    const fd = new FormData();
    fd.append("file", f);
    return submit(() => api("homeowner", `/cases/${view!.case.id}/items/vents/evidence`, { method: "POST", body: fd, headers: { "Idempotency-Key": key() } }));
  };
  const newCase = () => submit(async () => {
    await getSession("homeowner", { fresh: true });
  });

  const latest = item?.attempts[0];
  const shown: Verdict | null = (checking ? latest?.output : item?.decision) ?? latest?.output ?? null;
  const shownOutcome = checking ? "checking" : item?.state;
  const imgUrl = useAuthImage("homeowner", latest ? `/evidence/${latest.id}/image` : null);

  return (
    <div className="mx-auto max-w-6xl space-y-6">
      <div className="flex items-end justify-between">
        <div>
          <p className="text-xs font-medium uppercase tracking-wider text-slate-500">Homeowner view</p>
          <h1 className="text-2xl font-semibold tracking-tight">{view?.case.label ?? "Your home"}</h1>
        </div>
        <button onClick={newCase} className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm text-slate-700 hover:bg-slate-50">New demo home</button>
      </div>

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-[1fr_340px]">
        <div className="space-y-6">
          <Card title="Foundation and attic vents" right={<OutcomeBadge outcome={shownOutcome} />}>
            <div className="grid gap-5 xl:grid-cols-[1.5fr_1fr]">
              <div className="relative">
                <EvidenceImage src={imgUrl} boxes={checking ? [] : shown?.boxes} outcome={item?.state} />
                {checking && (
                  <div className="absolute inset-0 flex items-center justify-center rounded-lg bg-slate-900/45 backdrop-blur-[1px]">
                    <div className="flex items-center gap-2 rounded-full bg-white px-4 py-2 text-sm font-medium text-slate-700 shadow"><Spinner /> Measuring mesh openings…</div>
                  </div>
                )}
              </div>
              <div className="flex flex-col">
                <h3 className="text-lg font-semibold leading-snug">{HEADLINE[shownOutcome ?? "awaiting_evidence"] ?? shownOutcome}</h3>
                {!checking && shown && (
                  <>
                    <p className="mt-2 text-sm text-slate-600">{shown.reason}</p>
                    {shown.guidance && item?.state !== "verified" && (
                      <div className="mt-3 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-900"><b>Next:</b> {shown.guidance}</div>
                    )}
                    {item?.referral && item.state === "referred" && (
                      <p className="mt-3 text-xs text-slate-500">Referral {item.referral.reason_code.replace(/_/g, " ")}. Most are reviewed within one business day.</p>
                    )}
                  </>
                )}
                {!shown && !checking && (
                  <p className="mt-2 text-sm text-slate-600">Hold a US quarter flat against the screen, fill the frame with the vent, and keep the phone square to it.</p>
                )}
                <div className="mt-auto pt-5">
                  <input ref={fileRef} type="file" accept="image/*" capture="environment" className="hidden"
                    onChange={(e) => { const f = e.target.files?.[0]; if (f) sendFile(f); e.target.value = ""; }} />
                  <button disabled={busy || checking || !view} onClick={() => fileRef.current?.click()}
                    className="w-full rounded-lg bg-slate-900 px-4 py-2.5 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-50">
                    {latest ? "Retake photo" : "Upload a photo"}
                  </button>
                </div>
              </div>
            </div>
            {!checking && shown?.evidence?.measurement && (
              <div className="mt-5 border-t border-slate-100 pt-4"><ApertureBand m={shown.evidence.measurement} /></div>
            )}
            <ErrorNote error={error} />
          </Card>

          <Card title="Demo photos" right={<span className="text-xs text-slate-500">Synthetic vents with known mesh size</span>}>
            <div className="grid grid-cols-4 gap-3 2xl:grid-cols-7">
              {samples.map((s) => (
                <button key={s.name} disabled={busy || checking || !view} onClick={() => sendSample(s.name)}
                  className="group text-left disabled:opacity-50">
                  {/* eslint-disable-next-line @next/next/no-img-element */}
                  <img src={`${API}/demo/samples/${s.name}/image`} alt={s.label} className="aspect-[4/3] w-full rounded-md object-cover ring-1 ring-slate-200 transition group-hover:ring-2 group-hover:ring-slate-900" />
                  <div className="mt-1 text-[11px] leading-tight text-slate-600">{s.label}</div>
                </button>
              ))}
            </div>
          </Card>
        </div>

        <div className="space-y-6">
          <Card title="Annual premium">
            {view ? (
              <>
                <Ticker value={view.premium} className="text-4xl font-semibold tracking-tight" />
                <dl className="mt-4 space-y-2 text-sm">
                  <div className="flex justify-between"><dt className="text-slate-500">Base premium</dt><dd className="tabular-nums">{money(view.case.base_premium)}</dd></div>
                  {view.items.map((i) => (
                    <div key={i.item_type} className="flex justify-between">
                      <dt className="text-slate-500">Ember-resistant vents ({Math.round(i.discount_rate * 100)}%)</dt>
                      <dd className={`tabular-nums ${i.state === "verified" ? "text-emerald-700" : "text-slate-400"}`}>
                        {i.state === "verified" ? `−${money(i.discount_rate * view.case.base_premium)}` : "not yet"}
                      </dd>
                    </div>
                  ))}
                  <div className="flex justify-between text-slate-400"><dt>5-ft ember-resistant zone</dt><dd>next skill</dd></div>
                  <div className="flex justify-between text-slate-400"><dt>Enclosed eaves</dt><dd>next skill</dd></div>
                </dl>
                <p className="mt-4 text-[11px] text-slate-500">Illustrative numbers for the demo, not a filed rate.</p>
              </>
            ) : <Spinner />}
          </Card>

          <Card title="Attempts">
            <ol className="space-y-3">
              {item?.attempts.map((a) => (
                <li key={a.id} className="flex items-start justify-between gap-3 text-sm">
                  <div>
                    <div className="font-medium">Photo {a.revision}</div>
                    <div className="text-xs text-slate-500">{a.output?.reason_code === "provider_unavailable" ? "photo checker not available" : a.output?.reason_code?.replace(/_/g, " ") ?? "checking"} · {ago(a.created_at)}</div>
                  </div>
                  {a.outcome ? <OutcomeBadge outcome={a.outcome} /> : <Badge tone="blue">{OUTCOME.checking.label}</Badge>}
                </li>
              ))}
              {!item?.attempts.length && <li className="text-sm text-slate-500">No photos yet.</li>}
            </ol>
          </Card>
        </div>
      </div>
    </div>
  );
}
