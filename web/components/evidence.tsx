"use client";

import { useState } from "react";
import { LIMIT_MAX, LIMIT_MIN, mm } from "./ui";

export type Box = { label: string; x0: number; y0: number; x1: number; y1: number };
export type Measurement = {
  pitch_mm: number; wire_mm: number; aperture_mm: number; aperture_low_mm: number; aperture_high_mm: number;
  period_px: number; px_per_mm: number; scale_method: string; periodicity_snr: number; contrast: number;
};
export type Verdict = {
  outcome: string; reason_code: string; reason: string; guidance?: string | null; provider?: string;
  boxes?: Box[]; evidence?: { image_quality?: string; quality_issues?: string[]; scale_reference?: string; mesh_visibility?: string; measurement?: Measurement | null } | null;
};

const TONE_COLOR: Record<string, string> = {
  verified: "#059669", needs_retake: "#e11d48", remediation_required: "#e11d48", referred: "#d97706",
};

/** Photo with the skill's boxes drawn over it, in the photo's own pixel coordinates. */
export function EvidenceImage({ src, boxes = [], outcome, className = "" }: { src: string | null; boxes?: Box[]; outcome?: string; className?: string }) {
  const [size, setSize] = useState<{ w: number; h: number } | null>(null);
  const color = (outcome && TONE_COLOR[outcome]) || "#0284c7";
  const hasMeasured = boxes.some((b) => b.label === "measured_region");
  const fs = size ? Math.max(18, size.w / 34) : 18;
  return (
    <div className={`relative overflow-hidden rounded-lg bg-slate-900 ${className}`}>
      {src ? (
        // eslint-disable-next-line @next/next/no-img-element
        <img src={src} alt="Vent photo" className="block h-auto w-full" onLoad={(e) => setSize({ w: e.currentTarget.naturalWidth, h: e.currentTarget.naturalHeight })} />
      ) : (
        <div className="flex aspect-[4/3] items-center justify-center text-sm text-slate-400">No photo yet</div>
      )}
      {src && size && (
        <svg viewBox={`0 0 ${size.w} ${size.h}`} className="pointer-events-none absolute inset-0 h-full w-full">
          {boxes.map((b, i) => {
            if (b.label === "coin") {
              const r = (b.x1 - b.x0) / 2;
              return (
                <g key={i}>
                  <circle cx={b.x0 + r} cy={b.y0 + r} r={r} fill="none" stroke="#38bdf8" strokeWidth={fs / 5} />
                  <Tag x={b.x0} y={b.y0 - fs * 0.4} fs={fs} color="#0284c7" text="scale: US quarter 24.26 mm" maxX={size.w} />
                </g>
              );
            }
            const main = b.label === "measured_region" || (b.label === "vent_screen" && !hasMeasured);
            const stroke = main ? color : "rgba(255,255,255,0.75)";
            return (
              <g key={i}>
                <rect x={b.x0} y={b.y0} width={b.x1 - b.x0} height={b.y1 - b.y0} fill={main ? `${color}14` : "none"} stroke={stroke}
                  strokeWidth={main ? fs / 3.5 : fs / 8} strokeDasharray={main ? undefined : `${fs / 2} ${fs / 3}`} className={main ? "box-pop" : ""} />
                {main && <Tag x={b.x0} y={b.y0 - fs * 0.4} fs={fs} color={color} text={b.label === "measured_region" ? "measured mesh" : "vent screen"} maxX={size.w} />}
              </g>
            );
          })}
        </svg>
      )}
    </div>
  );
}

function Tag({ x, y, fs, color, text, maxX }: { x: number; y: number; fs: number; color: string; text: string; maxX: number }) {
  const w = text.length * fs * 0.56 + fs;
  const yy = Math.max(fs * 1.3, y);
  x = Math.max(0, Math.min(x, maxX - w));
  return (
    <g>
      <rect x={x} y={yy - fs * 1.15} width={w} height={fs * 1.45} rx={fs * 0.3} fill={color} />
      <text x={x + fs / 2} y={yy} fontSize={fs} fill="white" fontFamily="ui-sans-serif, system-ui" fontWeight={600}>{text}</text>
    </g>
  );
}

/** Measured opening with its uncertainty band against the 1/16"–1/8" rule. */
export function ApertureBand({ m }: { m?: Measurement | null }) {
  if (!m) return <p className="text-sm text-slate-500">No measurement: the photo was not measurable.</p>;
  const lo = Math.min(1.0, m.aperture_low_mm - 0.3);
  const hi = Math.max(4.0, Math.min(m.aperture_high_mm + 0.5, 8));
  const X = (v: number) => `${((Math.min(Math.max(v, lo), hi) - lo) / (hi - lo)) * 100}%`;
  const inside = m.aperture_low_mm >= LIMIT_MIN && m.aperture_high_mm <= LIMIT_MAX;
  const outside = m.aperture_high_mm < LIMIT_MIN || m.aperture_low_mm > LIMIT_MAX;
  const tone = inside ? "bg-emerald-600" : outside ? "bg-rose-600" : "bg-amber-500";
  return (
    <div>
      <div className="relative h-12">
        <div className="absolute inset-x-0 top-5 h-2 rounded-full bg-slate-100" />
        <div className="absolute top-5 h-2 bg-emerald-100" style={{ left: X(LIMIT_MIN), width: `calc(${X(LIMIT_MAX)} - ${X(LIMIT_MIN)})` }} />
        {[LIMIT_MIN, LIMIT_MAX].map((v) => (
          <div key={v} className="absolute top-2 h-8 w-px bg-emerald-600/60" style={{ left: X(v) }} />
        ))}
        <div className={`absolute top-[17px] h-3.5 rounded-full opacity-35 ${tone}`} style={{ left: X(m.aperture_low_mm), width: `calc(${X(m.aperture_high_mm)} - ${X(m.aperture_low_mm)})` }} />
        <div className={`absolute top-[14px] h-5 w-1.5 -translate-x-1/2 rounded-full ${tone}`} style={{ left: X(m.aperture_mm) }} />
      </div>
      <div className="relative h-5 text-[11px] text-slate-500">
        <span className="absolute -translate-x-1/2" style={{ left: X(LIMIT_MIN) }}>1/16″ · 1.59</span>
        <span className="absolute -translate-x-1/2" style={{ left: X(LIMIT_MAX) }}>1/8″ · 3.18</span>
      </div>
      <p className="mt-2 text-sm text-slate-700">
        Opening <b className="tabular-nums">{mm(m.aperture_mm)}</b>, 95% band <span className="tabular-nums">{m.aperture_low_mm.toFixed(2)}–{m.aperture_high_mm.toFixed(2)} mm</span>
        <span className="text-slate-500"> · pitch {mm(m.pitch_mm)} · wire {mm(m.wire_mm)} · scale {m.scale_method.replace(/_/g, " ")}</span>
      </p>
    </div>
  );
}
