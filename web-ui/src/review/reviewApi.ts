// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Peter White / axoviq.com
import { apiFetch, errorText } from "../auth/apiFetch";

export interface Candidate {
    slug: string;
    title: string;
    confidence: string;
    created: string;
    replaces_existing: boolean;
}

export interface CandidatePage extends Candidate {
    sources: string[];
    body: string;
    version: string;                   // of the text shown; an approval carries it back
}

export type Decision = "promote" | "discard";
export type DecisionResult =
    { ok: true } | { ok: false; gone: boolean; changed: boolean; message: string };

const url = (slug: string) => `/candidates/${encodeURIComponent(slug)}`;

export async function listCandidates(): Promise<Candidate[]> {
    const resp = await apiFetch("/candidates", { cache: "no-store" });
    if (!resp.ok) throw new Error(errorText(resp));
    return resp.json();
}

/** `null` when the page is no longer waiting. */
export async function readCandidate(slug: string): Promise<CandidatePage | null> {
    const resp = await apiFetch(url(slug), { cache: "no-store" });
    if (resp.status === 404) return null;
    if (!resp.ok) throw new Error(errorText(resp));
    return resp.json();
}

export async function decideCandidate(slug: string, action: Decision, version: string): Promise<DecisionResult> {
    let resp: Response;
    try {
        resp = await apiFetch(`${url(slug)}/${action}`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ version }),
        });
    } catch {
        return { ok: false, gone: false, changed: false, message: "Could not reach the server" };
    }
    if (resp.ok) return { ok: true };
    const changed = resp.status === 409;
    const detail = changed ? (await resp.json().catch(() => null))?.detail : null;
    return { ok: false, gone: resp.status === 404, changed, message: String(detail ?? errorText(resp)) };
}
