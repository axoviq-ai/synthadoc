// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Peter White / axoviq.com
import { describe, it, expect, vi, afterEach, beforeEach } from "vitest";
import { apiFetch, errorText, setAuthHandlers, setAuthSession } from "./apiFetch";

type Call = { url: string; init?: RequestInit };

const reply = (status: number, body: unknown = {}, headers: Record<string, string> = {}) =>
    new Response(JSON.stringify(body), { status, headers });

const meBody = (name: string, csrf: string) => ({
    type: "user", name, role: "viewer", scopes: ["read"], must_change_password: false, csrf_token: csrf,
});

/** Answers in order; /auth/me answers are given separately. */
function stubFetch(answers: Response[], me?: Response) {
    const calls: Call[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
        calls.push({ url, init });
        if (url === "/auth/me") return me!.clone();
        return answers.shift()!;
    }));
    return calls;
}

const csrfOf = (call: Call) => new Headers(call.init?.headers).get("X-CSRF-Token");

const onSignedOut = vi.fn();
const onUserChanged = vi.fn();
const onRefusedWithoutSession = vi.fn();

beforeEach(() => {
    setAuthHandlers({ onSignedOut, onUserChanged, onRefusedWithoutSession });
    setAuthSession({ name: "alice", csrf: "t1" });
});
afterEach(() => { vi.unstubAllGlobals(); vi.clearAllMocks(); setAuthSession(null); });

describe("apiFetch", () => {
    it("sends the token on a state-changing request only", async () => {
        const calls = stubFetch([reply(200), reply(200)]);
        await apiFetch("/sessions", { method: "POST", headers: { "Content-Type": "application/json" } });
        await apiFetch("/status");
        expect(csrfOf(calls[0])).toBe("t1");
        expect(new Headers(calls[0].init?.headers).get("Content-Type")).toBe("application/json");
        expect(csrfOf(calls[1])).toBeNull();
    });

    it("is a plain fetch without a session", async () => {
        setAuthSession(null);
        const calls = stubFetch([reply(401)]);
        await apiFetch("/sessions", { method: "POST" });
        expect(csrfOf(calls[0])).toBeNull();
        expect(onSignedOut).not.toHaveBeenCalled();
        expect(onRefusedWithoutSession).toHaveBeenCalledTimes(1);
    });

    it("reports a 401 once /auth/me confirms the session is gone", async () => {
        stubFetch([reply(401)], reply(401));
        const resp = await apiFetch("/status");
        expect(resp.status).toBe(401);
        expect(onSignedOut).toHaveBeenCalledTimes(1);
    });

    it("retries a 403 once with the new token of the same user", async () => {
        const calls = stubFetch([reply(403), reply(403)], reply(200, meBody("alice", "t2")));
        const resp = await apiFetch("/action/confirm", { method: "POST", body: "{}" });
        expect(resp.status).toBe(403);
        expect(calls.map((c) => c.url)).toEqual(["/action/confirm", "/auth/me", "/action/confirm"]);
        expect(csrfOf(calls[2])).toBe("t2");
    });

    it("returns the 403 when the token is unchanged", async () => {
        const calls = stubFetch([reply(403)], reply(200, meBody("alice", "t1")));
        expect((await apiFetch("/jobs/ingest", { method: "POST" })).status).toBe(403);
        expect(calls.length).toBe(2);
    });

    it("reports a changed user instead of repeating the request", async () => {
        const calls = stubFetch([reply(403)], reply(200, meBody("bob", "t2")));
        await apiFetch("/jobs/ingest", { method: "POST" });
        expect(onUserChanged).toHaveBeenCalledTimes(1);
        expect(calls.length).toBe(2);
    });

    it("reports a session that is gone", async () => {
        stubFetch([reply(403)], reply(401));
        await apiFetch("/jobs/ingest", { method: "POST" });
        expect(onSignedOut).toHaveBeenCalledTimes(1);
    });

    it("does not retry a refused read", async () => {
        const calls = stubFetch([reply(403)]);
        await apiFetch("/audit/events");
        expect(calls.length).toBe(1);
    });
});

describe("errorText", () => {
    it("says how long to wait on a 429", () => {
        expect(errorText(reply(429, {}, { "Retry-After": "30" }))).toBe("Too many requests; try again in 30 s");
        expect(errorText(reply(500))).toBe("HTTP 500");
    });

    it.each([["soon", 60], ["-1", 60], ["86400", 300]])("shows a sane wait for Retry-After %j", (header, shown) => {
        expect(errorText(reply(429, {}, { "Retry-After": header }))).toBe(`Too many requests; try again in ${shown} s`);
    });
});

describe("a 401 that may be late", () => {
    // Signing in again, here or in another tab, ends the session a request was sent with.
    it("keeps the user when the session was only replaced, and takes the new token", async () => {
        const calls = stubFetch([reply(401), reply(200)], reply(200, meBody("alice", "t2")));
        expect((await apiFetch("/status")).status).toBe(401);
        expect(onSignedOut).not.toHaveBeenCalled();
        await apiFetch("/sessions", { method: "POST" });
        expect(csrfOf(calls[2])).toBe("t2");
    });

    it("reports another user taking over", async () => {
        stubFetch([reply(401)], reply(200, meBody("bob", "t2")));
        await apiFetch("/status");
        expect(onUserChanged).toHaveBeenCalledTimes(1);
        expect(onSignedOut).not.toHaveBeenCalled();
    });

    it("signs nobody out when /auth/me cannot say", async () => {
        stubFetch([reply(401)], reply(500));
        await apiFetch("/status");
        expect(onSignedOut).not.toHaveBeenCalled();
    });

    it("ignores refusals while this tab's password change is still in progress", async () => {
        let finish!: (r: Response) => void;
        const asked: string[] = [];
        vi.stubGlobal("fetch", vi.fn((url: string) => {
            asked.push(url);
            if (url === "/auth/password") return new Promise<Response>((r) => { finish = r; });
            return Promise.resolve(reply(url === "/sessions" ? 403 : 401));
        }));
        const changing = apiFetch("/auth/password", { method: "POST" });
        await apiFetch("/status");
        await apiFetch("/sessions", { method: "POST" });
        expect(asked).not.toContain("/auth/me");
        expect(onSignedOut).not.toHaveBeenCalled();
        finish(reply(200));
        await changing;
        await apiFetch("/status");
        expect(onSignedOut).toHaveBeenCalledTimes(1);
    });
});
