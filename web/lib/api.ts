"use client";

import { useEffect, useState } from "react";

export const API = process.env.NEXT_PUBLIC_API ?? "http://127.0.0.1:8765/api";
export type Role = "homeowner" | "underwriter" | "operator";

export class ApiError extends Error {
  constructor(public status: number, public body: unknown) {
    super(typeof body === "object" && body && "reason" in body ? String((body as { reason: unknown }).reason) : `HTTP ${status}`);
  }
}

type Session = { token: string; case_id?: string; exp: number };

function expOf(token: string): number {
  try {
    const part = token.split(".")[1].replace(/-/g, "+").replace(/_/g, "/");
    return JSON.parse(atob(part)).exp as number;
  } catch {
    return 0;
  }
}

const pending: Partial<Record<Role, Promise<Session>>> = {};

/** Demo sign-in: the local API issues a role-scoped token. Real deployments use the IdP. */
export async function getSession(role: Role, opts: { fresh?: boolean } = {}): Promise<Session> {
  const key = `fb.session.${role}`;
  if (!opts.fresh) {
    const cached = localStorage.getItem(key);
    if (cached) {
      const s = JSON.parse(cached) as Session;
      if (s.exp > Date.now() / 1000 + 60) return s;
    }
  }
  if (!opts.fresh && pending[role]) return pending[role]!;
  const prevCase = role === "homeowner" && !opts.fresh ? (JSON.parse(localStorage.getItem(key) ?? "null") as Session | null)?.case_id : undefined;
  const p = (async () => {
    const r = await fetch(`${API}/demo/session`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ role, case_id: prevCase ?? null }),
    });
    if (!r.ok) throw new ApiError(r.status, await r.json().catch(() => null));
    const body = (await r.json()) as { token: string; case_id?: string };
    const s = { ...body, exp: expOf(body.token) };
    localStorage.setItem(key, JSON.stringify(s));
    return s;
  })();
  pending[role] = p;
  try {
    return await p;
  } finally {
    delete pending[role];
  }
}

export async function api<T = unknown>(role: Role, path: string, init: RequestInit = {}): Promise<T> {
  const { token } = await getSession(role);
  const r = await fetch(`${API}${path}`, {
    ...init,
    headers: { ...(init.headers ?? {}), Authorization: `Bearer ${token}` },
  });
  const isJson = r.headers.get("content-type")?.includes("json");
  const body = isJson ? await r.json() : await r.text();
  if (!r.ok) throw new ApiError(r.status, body);
  return body as T;
}

export function postJson<T = unknown>(role: Role, path: string, data: unknown) {
  return api<T>(role, path, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(data) });
}

/** Images behind authorization: fetch with the bearer token, show as an object URL. */
export function useAuthImage(role: Role, path: string | null | undefined) {
  const [url, setUrl] = useState<string | null>(null);
  useEffect(() => {
    if (!path) {
      setUrl(null);
      return;
    }
    let revoked = false;
    let obj: string | null = null;
    (async () => {
      const { token } = await getSession(role);
      const r = await fetch(`${API}${path}`, { headers: { Authorization: `Bearer ${token}` } });
      if (!r.ok || revoked) return;
      obj = URL.createObjectURL(await r.blob());
      setUrl(obj);
    })();
    return () => {
      revoked = true;
      if (obj) URL.revokeObjectURL(obj);
    };
  }, [role, path]);
  return url;
}

/** Poll a loader every `ms` while mounted (and the tab is visible). */
export function usePoll<T>(load: () => Promise<T>, ms: number, deps: unknown[]) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<ApiError | Error | null>(null);
  const [tick, setTick] = useState(0);
  useEffect(() => {
    let alive = true;
    const run = async () => {
      if (document.hidden) return;
      try {
        const d = await load();
        if (alive) {
          setData(d);
          setError(null);
        }
      } catch (e) {
        if (alive) setError(e as Error);
      }
    };
    run();
    const t = setInterval(run, ms);
    return () => {
      alive = false;
      clearInterval(t);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, tick]);
  return { data, error, reload: () => setTick((x) => x + 1) };
}
