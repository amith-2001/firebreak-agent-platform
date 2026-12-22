"use client";

import { ReactNode, useEffect, useRef, useState } from "react";

export const LIMIT_MIN = 25.4 / 16;
export const LIMIT_MAX = 25.4 / 8;

export function Card({ title, right, children, className = "" }: { title?: ReactNode; right?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={`rounded-xl border border-slate-200 bg-white shadow-[0_1px_2px_rgba(15,23,42,0.04)] ${className}`}>
      {(title || right) && (
        <header className="flex items-center justify-between gap-3 border-b border-slate-100 px-5 py-3">
          <h2 className="text-[13px] font-semibold tracking-wide text-slate-700">{title}</h2>
          {right}
        </header>
      )}
      <div className="p-5">{children}</div>
    </section>
  );
}

const TONES = {
  green: "bg-emerald-50 text-emerald-700 ring-emerald-600/20",
  red: "bg-rose-50 text-rose-700 ring-rose-600/20",
  amber: "bg-amber-50 text-amber-800 ring-amber-600/25",
  blue: "bg-sky-50 text-sky-700 ring-sky-600/20",
  gray: "bg-slate-100 text-slate-600 ring-slate-500/15",
  violet: "bg-violet-50 text-violet-700 ring-violet-600/20",
} as const;
export type Tone = keyof typeof TONES;

export function Badge({ tone = "gray", children }: { tone?: Tone; children: ReactNode }) {
  return <span className={`inline-flex items-center rounded-md px-2 py-0.5 text-xs font-medium ring-1 ring-inset ${TONES[tone]}`}>{children}</span>;
}

export const OUTCOME: Record<string, { label: string; tone: Tone }> = {
  verified: { label: "Verified", tone: "green" },
  needs_retake: { label: "Retake needed", tone: "red" },
  remediation_required: { label: "Needs a fix", tone: "red" },
  referred: { label: "With an underwriter", tone: "amber" },
  verification_pending: { label: "Not checked yet", tone: "gray" },
  checking: { label: "Checking…", tone: "blue" },
  awaiting_evidence: { label: "Photo needed", tone: "gray" },
  approve: { label: "Approve", tone: "green" },
  reject: { label: "Reject", tone: "red" },
  request_retake: { label: "Request retake", tone: "amber" },
  inspect_onsite: { label: "Inspect on site", tone: "violet" },
};

export function OutcomeBadge({ outcome }: { outcome?: string | null }) {
  if (!outcome) return <Badge>—</Badge>;
  const o = OUTCOME[outcome] ?? { label: outcome, tone: "gray" as Tone };
  return <Badge tone={o.tone}>{o.label}</Badge>;
}

export function Stat({ label, value, sub, tone }: { label: string; value: ReactNode; sub?: ReactNode; tone?: "good" | "bad" }) {
  const color = tone === "good" ? "text-emerald-700" : tone === "bad" ? "text-rose-700" : "text-slate-900";
  return (
    <div className="rounded-xl border border-slate-200 bg-white px-5 py-4">
      <div className="text-xs font-medium uppercase tracking-wider text-slate-500">{label}</div>
      <div className={`mt-1 text-2xl font-semibold tabular-nums ${color}`}>{value}</div>
      {sub && <div className="mt-0.5 text-xs text-slate-500">{sub}</div>}
    </div>
  );
}

export const money = (x: number) => x.toLocaleString("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 });
export const mm = (x?: number | null, d = 2) => (x == null ? "—" : `${x.toFixed(d)} mm`);
export const ago = (t: number) => {
  const s = Math.max(0, Date.now() / 1000 - t);
  if (s < 60) return `${Math.round(s)}s ago`;
  if (s < 3600) return `${Math.round(s / 60)}m ago`;
  return `${Math.round(s / 3600)}h ago`;
};
export const short = (id?: string | null) => (id ? id.replace(/^(\w+?_)/, "").slice(0, 8) : "—");

/** Animated currency: counts from the previous value to the new one. */
export function Ticker({ value, className = "" }: { value: number; className?: string }) {
  const [shown, setShown] = useState(value);
  const [flash, setFlash] = useState<"down" | "up" | null>(null);
  const from = useRef(value);
  useEffect(() => {
    const start = from.current;
    if (start === value) return;
    setFlash(value < start ? "down" : "up");
    const t0 = performance.now();
    let raf = 0;
    const step = (t: number) => {
      const k = Math.min(1, (t - t0) / 1100);
      const e = 1 - Math.pow(1 - k, 3);
      setShown(start + (value - start) * e);
      if (k < 1) raf = requestAnimationFrame(step);
      else {
        from.current = value;
        setTimeout(() => setFlash(null), 900);
      }
    };
    raf = requestAnimationFrame(step);
    return () => cancelAnimationFrame(raf);
  }, [value]);
  const color = flash === "down" ? "text-emerald-600" : flash === "up" ? "text-rose-600" : "";
  return <span className={`tabular-nums transition-colors duration-500 ${color} ${className}`}>{money(shown)}</span>;
}

export function Spinner({ className = "" }: { className?: string }) {
  return <span className={`inline-block h-4 w-4 animate-spin rounded-full border-2 border-sky-200 border-t-sky-600 ${className}`} />;
}

export function ErrorNote({ error }: { error: unknown }) {
  if (!error) return null;
  return <div className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-800">{String((error as Error).message ?? error)}</div>;
}

export function Hash({ v }: { v?: string | null }) {
  return <code className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[11px] text-slate-600">{v ? v.slice(0, 10) : "—"}</code>;
}
