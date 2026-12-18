// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Peter White / axoviq.com
import { describe, it, expect, vi, afterEach } from "vitest";
import { changePassword, fetchMe, login, logout } from "./authApi";
import { setAuthSession } from "./apiFetch";

const reply = (status: number, body: unknown = {}, headers: Record<string, string> = {}) =>
    new Response(JSON.stringify(body), { status, headers });

function stubFetch(...answers: (Response | Error)[]) {
    const fetch = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>(async () => {
        const next = answers.shift()!;
        if (next instanceof Error) throw next;
        return next;
    });
    vi.stubGlobal("fetch", fetch);
    return fetch;
}

afterEach(() => { vi.unstubAllGlobals(); setAuthSession(null); });

describe("fetchMe", () => {
    it.each([
        [reply(409), { kind: "off" }],
        [reply(401), { kind: "signedOut" }],
        [reply(429, {}, { "Retry-After": "12" }), { kind: "limited", retryAfter: 12 }],
        [reply(500), { kind: "error" }],
        [new Error("offline"), { kind: "error" }],
    ])("reads %o", async (answer, expected) => {
        stubFetch(answer);
        expect(await fetchMe()).toEqual(expected);
    });

    it("reads a signed-in user", async () => {
        stubFetch(reply(200, { name: "ann", role: "viewer", scopes: ["read"],
                               must_change_password: true, csrf_token: "t" }));
        expect(await fetchMe()).toEqual({
            kind: "user", csrf: "t",
            me: { name: "ann", role: "viewer", scopes: ["read"], mustChangePassword: true },
        });
    });
});

describe("login", () => {
    it("sends the name and password as typed", async () => {
        const fetch = stubFetch(reply(200, { user: { name: "zoë" }, csrf_token: "t" }));
        expect(await login("zoë", "pässwörd 长")).toEqual({ ok: true });
        expect(JSON.parse(String(fetch.mock.calls[0][1]?.body))).toEqual(
            { username: "zoë", password: "pässwörd 长" });
    });

    it.each([
        [reply(401, { detail: "Invalid user name or password" }), "Invalid user name or password"],
        [reply(429, { detail: "Too many attempts; try again later" }, { "Retry-After": "8" }),
         "Too many attempts; try again later (8 s)"],
        [reply(404), "Sign-in is not available on this address. Open the wiki's public address."],
        [new Error("offline"), "Could not reach the server"],
    ])("explains a failure", async (answer, message) => {
        stubFetch(answer);
        expect(await login("ann", "x")).toMatchObject({ ok: false, message });
    });
});

describe("a 429 on sign-in shows the same sane wait as /auth/me", () => {
    it.each([["soon", 60], ["0", 60], ["-5", 60], ["86400", 300], ["12", 12]])(
        "Retry-After %j is shown as %i s", async (header, shown) => {
            stubFetch(reply(429, { detail: "Too many attempts" }, { "Retry-After": header }));
            expect(await login("ann", "x")).toMatchObject({ ok: false, message: `Too many attempts (${shown} s)` });
        });
});

describe("logout and changePassword", () => {
    it("send the token and report the server's message", async () => {
        setAuthSession({ name: "ann", csrf: "t" });
        const fetch = stubFetch(reply(200, { ok: true }),
                                reply(400, { detail: "The current password is not correct" }));
        expect(await logout()).toEqual({ ok: true });
        expect(new Headers(fetch.mock.calls[0][1]?.headers).get("X-CSRF-Token")).toBe("t");
        setAuthSession({ name: "ann", csrf: "t" });
        expect(await changePassword("a", "b")).toEqual(
            { ok: false, message: "The current password is not correct", status: 400 });
    });
});
