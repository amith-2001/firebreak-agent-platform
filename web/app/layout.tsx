import type { Metadata } from "next";
import { Geist, Geist_Mono } from "next/font/google";
import Nav from "@/components/nav";
import "./globals.css";

const geistSans = Geist({ variable: "--font-geist-sans", subsets: ["latin"] });
const geistMono = Geist_Mono({ variable: "--font-geist-mono", subsets: ["latin"] });

export const metadata: Metadata = {
  title: "Firebreak · wildfire mitigation verification",
  description: "Skills, evals and permission-aware tools for photo-verified wildfire mitigation (demo).",
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="en" className={`${geistSans.variable} ${geistMono.variable} h-full antialiased`}>
      <body className="flex min-h-full bg-slate-50 text-slate-900">
        <aside className="sticky top-0 flex h-screen w-60 shrink-0 flex-col border-r border-slate-200 bg-white">
          <div className="flex items-center gap-2.5 px-5 py-5">
            <svg viewBox="0 0 24 24" className="h-7 w-7" aria-hidden>
              <rect width="24" height="24" rx="6" fill="#0f172a" />
              <path d="M12 4c1.5 3 4.5 4.6 4.5 8.4A4.5 4.5 0 0 1 12 17a4.5 4.5 0 0 1-4.5-4.6c0-2 1-3.2 2-4.2.2 1.4.8 2.2 1.6 2.6C11 8.6 11.3 6 12 4Z" fill="#f97316" />
              <path d="M4 20h16" stroke="#94a3b8" strokeWidth="1.6" strokeLinecap="round" />
            </svg>
            <div>
              <div className="text-sm font-semibold tracking-tight">Firebreak</div>
              <div className="text-[11px] text-slate-500">Agent platform · demo</div>
            </div>
          </div>
          <Nav />
          <div className="mt-auto border-t border-slate-100 px-5 py-4 text-[11px] leading-relaxed text-slate-500">
            Synthetic photos, illustrative pricing. Not an insurer&apos;s product or rates.
          </div>
        </aside>
        <main className="min-w-0 flex-1 px-8 py-7">{children}</main>
      </body>
    </html>
  );
}
