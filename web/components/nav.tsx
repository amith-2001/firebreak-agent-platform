"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

const LINKS = [
  { href: "/homeowner", label: "Homeowner", sub: "Upload and retake" },
  { href: "/review", label: "Underwriter queue", sub: "Referrals and triage" },
  { href: "/releases", label: "Skills and releases", sub: "Contracts, evals, gate" },
  { href: "/", label: "Operations", sub: "Decisions, policy, audit" },
];

export default function Nav() {
  const path = usePathname();
  return (
    <nav className="flex flex-col gap-0.5 px-3">
      {LINKS.map((l) => {
        const active = l.href === "/" ? path === "/" : path.startsWith(l.href);
        return (
          <Link key={l.href} href={l.href}
            className={`rounded-lg px-3 py-2 transition-colors ${active ? "bg-slate-900 text-white" : "text-slate-700 hover:bg-slate-100"}`}>
            <div className="text-[13px] font-medium">{l.label}</div>
            <div className={`text-[11px] ${active ? "text-slate-300" : "text-slate-500"}`}>{l.sub}</div>
          </Link>
        );
      })}
    </nav>
  );
}
