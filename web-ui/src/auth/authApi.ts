// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Peter White / axoviq.com

// The four /auth routes. None of these keeps the CSRF token: the caller decides whose
// token the app is using (see AuthGate), so a look at /auth/me cannot swap it unnoticed.

import { apiFetch } from "./apiFetch";

export interface Me { name: string; role: string; scopes: string[]; mustChangePassword: boolean }
export type MeResult =
    | { kind: "off" } | { kind: "signedOut" } | { kind: "user"; me: Me; csrf: string }
    | { kind: "limited"; retryAfter: number } | { kind: "error" };
export type AuthOutcome = { ok: true } | { ok: false; message: string; status?: number };

/** A Retry-After header as seconds to show: 60 when it is missing or makes no sense, never above 5 minutes. */
export function waitSeconds(header: string | null): number {
    const seconds = Number(header);
    return Number.isFinite(seconds) && seconds > 0 ? Math.min(Math.ceil(seconds), 300) : 60;
}

const UNREACHABLE: AuthOutcome = { ok: false, message: "Could not reach the server" };

export async function fetchMe(): Promise<MeResult> {
    try {
        const resp = await fetch("/auth/me", { cache: "no-store" });
        if (resp.status === 409) return { kind: "off" };
        if (resp.status === 401) return { kind: "signedOut" };
        if (resp.status === 429) {
            return { kind: "limited", retryAfter: waitSeconds(resp.headers.get("Retry-After")) };
        }
        if (!resp.ok) return { kind: "error" };
        const body = await resp.json();
        return {
            kind: "user",
            csrf: String(body.csrf_token ?? ""),
            me: {
                name: String(body.name), role: String(body.role),
                scopes: Array.isArray(body.scopes) ? body.scopes : [],
                mustChangePassword: body.must_change_password === true,
            },
        };
    } catch {
        return { kind: "error" };
    }
}

async function outcome(request: Promise<Response>): Promise<AuthOutcome> {
    try {
        const resp = await request;
        if (resp.ok) return { ok: true };
        if (resp.status === 404) {
            return { ok: false, message: "Sign-in is not available on this address. Open the wiki's public address." };
        }
        const body = await resp.json().catch(() => null);
        const detail = typeof body?.detail === "string" ? body.detail : `HTTP ${resp.status}`;
        const header = resp.status === 429 ? resp.headers.get("Retry-After") : null;
        const wait = header === null ? null : waitSeconds(header);
        return { ok: false, message: wait ? `${detail} (${wait} s)` : detail, status: resp.status };
    } catch {
        return UNREACHABLE;
    }
}

const json = (body: unknown): RequestInit => ({
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
});

export const login = (username: string, password: string) =>
    outcome(fetch("/auth/login", json({ username, password })));

export const logout = () => outcome(apiFetch("/auth/logout", { method: "POST" }));

export const changePassword = (current: string, next: string) =>
    outcome(apiFetch("/auth/password", json({ current_password: current, new_password: next })));
