// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 William Johnason / axoviq.com

import { apiFetch, errorText } from "./auth/apiFetch";

const BASE = "";  // same-origin; FastAPI serves at /query/stream etc.

export interface SessionInfo {
    session_id: string;
    mode: string;
    initial_hints: string[];
    wiki_name?: string;
    display_name?: string;
}

export interface ClarifyData {
    prompt: string;
    candidates: string[];
    action: string;
}

export interface ToolProgressData {
    tool: string;
    job_id?: string;
    message: string;
}

export interface ConfirmRequestData {
    session_id: string;
    run_id: string;
    message: string;
    yes_label: string;
    no_label: string;
    /** Unified diff string — present only for diff-review confirms (e.g. contradiction resolver). */
    diff?: string;
    /** Gate timeout in seconds sent by the server — drives the client-side countdown. */
    timeout_seconds?: number;
}

export interface ScopedEditBlock {
    id: string;
    old_text: string;
    new_text: string;
    status: "applied" | "rejected";
    rejection_reason: string | null;
}

export interface ScopedEditConfirmData {
    session_id: string;
    run_id: string;
    page_slug: string;
    current_body: string;
    accumulated_body: string;
    blocks: ScopedEditBlock[];
    default_tab: "blocks" | "page";
    header_message: string;
    timeout_seconds?: number;
    rationale?: string;
}

/** A background job a chat action started. */
export interface JobRef { id: string; kind: string }

export interface StreamCallbacks {
    onToken: (text: string) => void;
    /** The final answer text (citation links resolved); replaces the streamed tokens. */
    onAnswer?: (text: string) => void;
    onCitations: (citations: string[]) => void;
    onGap: (suggestions: string[]) => void;
    onDone: (nextHints: string[], prePrompt?: string, job?: JobRef) => void;
    onError: (msg: string) => void;
    onClarify?: (data: ClarifyData) => void;
    onNotice?: (text: string) => void;
    onToolProgress?: (data: ToolProgressData) => void;
    onConfirmRequest?: (data: ConfirmRequestData) => void;
    onScopedEditConfirm?: (data: ScopedEditConfirmData) => void;
}

export interface SessionSummary {
    session_id: string;
    mode: string;
    first_q: string;
    last_active: string;
    turn_count: number;
    questions: string[];
    /** false: another user's run, which this caller may read but not continue. Absent = continuable. */
    mine?: boolean;
}

export interface SessionMessage {
    role: string;
    content: string;
    citations: string[];
    gap_suggestions: string[];
}

export async function createSession(): Promise<SessionInfo> {
    const resp = await apiFetch(`${BASE}/sessions`, { method: "POST" });
    if (!resp.ok) throw new Error(errorText(resp));
    return resp.json();
}

export async function listSessions(limit = 20): Promise<SessionSummary[]> {
    const resp = await apiFetch(`${BASE}/sessions?limit=${limit}`, { cache: "no-store" });
    if (!resp.ok) throw new Error(errorText(resp));
    return resp.json();
}

export async function getSessionMessages(sessionId: string): Promise<SessionMessage[]> {
    const resp = await apiFetch(`${BASE}/sessions/${encodeURIComponent(sessionId)}/messages`);
    if (!resp.ok) throw new Error(errorText(resp));
    return resp.json();
}

export async function getHints(mode: string): Promise<string[]> {
    const resp = await apiFetch(`${BASE}/hints?mode=${encodeURIComponent(mode)}`);
    if (!resp.ok) return [];
    const data = await resp.json();
    return data.hints ?? [];
}

export interface LifecycleStatus {
    draft?: number;
    active?: number;
    contradicted?: number;
    stale?: number;
    orphan?: number;
    archived?: number;
    unlinted?: number;
    draft_candidates?: number;
    broken_wikilinks?: number;
    broken_citations?: number;
    content_health?: number;
}

export async function getLifecycleStatus(): Promise<LifecycleStatus> {
    const resp = await apiFetch(`${BASE}/lifecycle/status`, { cache: "no-store" });
    if (!resp.ok) throw new Error(errorText(resp));
    return resp.json();
}

/** Pages in wiki/ that lint has not published yet. */
export async function getDraftCount(): Promise<number> {
    const resp = await apiFetch(`${BASE}/lifecycle/drafts`, { cache: "no-store" });
    if (!resp.ok) throw new Error(errorText(resp));
    return (await resp.json()).count ?? 0;
}

export async function streamQuery(
    question: string,
    sessionId: string,
    callbacks: StreamCallbacks,
    signal?: AbortSignal,
    noCache?: boolean,
    timeoutSeconds?: number,
): Promise<void> {
    const params = new URLSearchParams({ q: question, session_id: sessionId });
    if (noCache) params.set("no_cache", "true");
    if (timeoutSeconds != null) params.set("timeout_seconds", String(timeoutSeconds));
    const resp = await apiFetch(`${BASE}/query/stream?${params}`, {
        headers: { Accept: "text/event-stream" },
        signal,
    });
    if (!resp.ok || !resp.body) {
        callbacks.onError(errorText(resp));
        return;
    }
    const reader = resp.body.getReader();
    const dec = new TextDecoder();
    let buf = "";
    let evt = "message";
    let terminated = false;
    try {
        while (true) {
            const { done, value } = await reader.read();
            if (done) break;
            buf += dec.decode(value, { stream: true });
            const lines = buf.split(/\r?\n/);
            buf = lines.pop() ?? "";
            for (const line of lines) {
                if (line.startsWith("event:")) {
                    evt = line.slice(6).trim();
                } else if (line.startsWith("data:")) {
                    try {
                        const data = JSON.parse(line.slice(5).trim());
                        if (evt === "done" || evt === "error") terminated = true;
                        dispatch(evt, data, callbacks);
                    } catch { /* ignore */ }
                } else if (line === "") {
                    // Blank line signals end of one SSE event record; reset event name for next record.
                    evt = "message";
                }
            }
        }
    } finally {
        if (!terminated) callbacks.onError("Stream ended unexpectedly");
        reader.cancel();
    }
}

export function dispatch(event: string, data: Record<string, unknown>, cb: StreamCallbacks) {
    switch (event) {
        case "token": {
            const text = typeof data.text === "string" ? data.text : "";
            cb.onToken(text);
            break;
        }
        case "answer": {
            if (typeof data.text === "string") cb.onAnswer?.(data.text);
            break;
        }
        case "citations": {
            const citations = Array.isArray(data.citations)
                ? (data.citations as unknown[]).filter((c): c is string => typeof c === "string")
                : [];
            cb.onCitations(citations);
            break;
        }
        case "gap": {
            const suggestions = Array.isArray(data.suggested_searches)
                ? (data.suggested_searches as unknown[]).filter((s): s is string => typeof s === "string")
                : [];
            cb.onGap(suggestions);
            break;
        }
        case "done": {
            const hints = Array.isArray(data.next_hints)
                ? (data.next_hints as unknown[]).filter((h): h is string => typeof h === "string")
                : [];
            const prePrompt = typeof data.pre_prompt === "string" ? data.pre_prompt : undefined;
            const job = typeof data.job_id === "string" && data.job_id && typeof data.job_kind === "string"
                ? { id: data.job_id, kind: data.job_kind } : undefined;
            cb.onDone(hints, prePrompt, job);
            break;
        }
        case "tool_progress": {
            if (cb.onToolProgress) {
                cb.onToolProgress({
                    tool: typeof data.tool === "string" ? data.tool : "",
                    job_id: typeof data.job_id === "string" ? data.job_id : undefined,
                    message: typeof data.message === "string" ? data.message : "",
                });
            }
            break;
        }
        case "confirm_request": {
            if (cb.onConfirmRequest) {
                cb.onConfirmRequest({
                    session_id: typeof data.session_id === "string" ? data.session_id : "",
                    run_id: typeof data.run_id === "string" ? data.run_id : "",
                    message: typeof data.message === "string" ? data.message : "",
                    yes_label: typeof data.yes_label === "string" ? data.yes_label : "Yes",
                    no_label: typeof data.no_label === "string" ? data.no_label : "No",
                    diff: typeof data.diff === "string" ? data.diff : undefined,
                });
            }
            break;
        }
        case "error": {
            const msg = typeof data.message === "string" ? data.message : "unknown error";
            cb.onError(msg);
            break;
        }
        case "clarify": {
            if (cb.onClarify) {
                const prompt = typeof data.prompt === "string" ? data.prompt : "";
                const candidates = Array.isArray(data.candidates)
                    ? (data.candidates as unknown[]).filter((c): c is string => typeof c === "string")
                    : [];
                const action = typeof data.action === "string" ? data.action : "";
                cb.onClarify({ prompt, candidates, action });
            }
            break;
        }
        case "notice": {
            if (cb.onNotice) {
                const text = typeof data.text === "string" ? data.text : "";
                cb.onNotice(text);
            }
            break;
        }
        case "scoped_edit_confirm": {
            if (cb.onScopedEditConfirm) {
                cb.onScopedEditConfirm(data as unknown as ScopedEditConfirmData);
            }
            break;
        }
    }
}

// ─── Cross-wiki types and stream function ─────────────────────────────────────

export interface WikiStatus {
    port: number | null;
    running: boolean;
}

export interface RegistryData {
    wikis: Record<string, WikiStatus>;
}

export async function getRegistry(): Promise<RegistryData> {
    const resp = await apiFetch("/registry", { cache: "no-store" });
    if (!resp.ok) throw new Error(errorText(resp));
    return resp.json();
}

export interface CrossWikiCallbacks extends StreamCallbacks {
    onWikisQuerying?: (wikis: string[]) => void;
    onWikisResult?: (responded: string[], offline: string[], unlinked: string[]) => void;
    onCrossWikiSkipped?: (reason: string) => void;
}

export async function streamCrossWikiQuery(
    question: string,
    sessionId: string,
    callbacks: CrossWikiCallbacks,
    signal?: AbortSignal,
    noCache?: boolean,
    timeoutSeconds?: number,
): Promise<void> {
    const params = new URLSearchParams({ q: question, session_id: sessionId });
    if (noCache) params.set("no_cache", "true");
    if (timeoutSeconds != null) params.set("timeout_seconds", String(timeoutSeconds));
    const resp = await apiFetch(`/cross-wiki/query/stream?${params}`, {
        headers: { Accept: "text/event-stream" },
        signal,
    });
    if (!resp.ok || !resp.body) {
        callbacks.onError(errorText(resp));
        return;
    }
    const reader = resp.body.getReader();
    const dec = new TextDecoder();
    let buf = "";
    let evt = "message";
    let terminated = false;
    try {
        while (true) {
            const { done, value } = await reader.read();
            if (done) break;
            buf += dec.decode(value, { stream: true });
            const lines = buf.split(/\r?\n/);
            buf = lines.pop() ?? "";
            for (const line of lines) {
                if (line.startsWith("event:")) {
                    evt = line.slice(6).trim();
                } else if (line.startsWith("data:")) {
                    try {
                        const data = JSON.parse(line.slice(5).trim());
                        if (evt === "done" || evt === "error") terminated = true;
                        dispatchCrossWiki(evt, data, callbacks);
                    } catch { /* ignore */ }
                } else if (line === "") {
                    evt = "message";
                }
            }
        }
    } finally {
        if (!terminated) callbacks.onError("Stream ended unexpectedly");
        reader.cancel();
    }
}

// dispatchCrossWiki handles ONLY the two new cross-wiki events.
// Everything else is delegated to the existing exported `dispatch` — no duplication.
export function dispatchCrossWiki(event: string, data: Record<string, unknown>, cb: CrossWikiCallbacks) {
    switch (event) {
        case "wikis_querying":
            cb.onWikisQuerying?.(Array.isArray(data.wikis) ? data.wikis as string[] : []);
            break;
        case "wikis_result":
            cb.onWikisResult?.(
                Array.isArray(data.responded) ? data.responded as string[] : [],
                Array.isArray(data.offline) ? data.offline as string[] : [],
                // Absent from a server older than 1.6.0.
                Array.isArray(data.unlinked) ? data.unlinked as string[] : [],
            );
            break;
        case "done": {
            // Handle cross-wiki-specific done fields, then delegate the rest
            const skipped = typeof data.cross_wiki_skipped === "boolean" ? data.cross_wiki_skipped : false;
            const skipReason = typeof data.cross_wiki_skip_reason === "string" ? data.cross_wiki_skip_reason : "";
            if (skipped) cb.onCrossWikiSkipped?.(skipReason);
            dispatch(event, data, cb);  // delegates onDone to the existing handler
            break;
        }
        default:
            dispatch(event, data, cb);  // reuse existing token/citations/gap/error handling
    }
}
