// @vitest-environment happy-dom
// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Peter White / axoviq.com
import { describe, it, expect, vi, afterEach, beforeEach } from "vitest";
import { renderHook, render, screen, cleanup, act, waitFor, fireEvent } from "@testing-library/react";
import { AuthContext, type Auth } from "../auth/authContext";
import App from "../App";
import { useCandidates } from "./useCandidates";

const item = (slug: string) => ({ slug, title: slug, confidence: "high", created: "2026-12-12",
                                  replaces_existing: false });
let urls: string[] = [];
let waiting = [item("a-page")];
let fail = false;

beforeEach(() => {
    urls = []; waiting = [item("a-page")]; fail = false;
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
        urls.push(url);
        if (fail) throw new Error("down");
        const body = url === "/candidates" ? waiting
            : url === "/sessions" ? { session_id: "s", mode: "POWER_USER", initial_hints: [] }
            : url.startsWith("/sessions?") ? [] : {};
        return new Response(JSON.stringify(body));
    }));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.useRealTimers(); });

const asked = () => urls.filter((u) => u === "/candidates").length;
const tick = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

describe("useCandidates", () => {
    it("reads at once, every 20 s, and on refresh", async () => {
        vi.useFakeTimers();
        const { result } = renderHook(() => useCandidates(true));
        await tick(0);
        expect(result.current.candidates.map((c) => c.slug)).toEqual(["a-page"]);
        await tick(20_000);
        expect(asked()).toBe(2);
        await act(async () => { result.current.refresh(); });
        expect(asked()).toBe(3);
    });

    it("does not ask while the page is hidden", async () => {
        vi.useFakeTimers();
        renderHook(() => useCandidates(true));
        await tick(0);
        const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
        await tick(60_000);
        expect(asked()).toBe(1);
        visibility.mockRestore();
    });

    it("keeps the last list when a read fails", async () => {
        vi.useFakeTimers();
        const { result } = renderHook(() => useCandidates(true));
        await tick(0);
        fail = true;
        await tick(20_000);
        expect(result.current.candidates.map((c) => c.slug)).toEqual(["a-page"]);
    });

    it("asks nothing when not enabled", async () => {
        vi.useFakeTimers();
        const { result } = renderHook(() => useCandidates(false));
        await tick(60_000);
        expect(asked()).toBe(0);
        expect(result.current.candidates).toEqual([]);
    });
});

function app(scopes: string[]) {
    const auth: Auth = { me: { name: "ann", role: "r", scopes, mustChangePassword: false },
                         signOut: async () => {}, openPasswordForm: () => {} };
    return render(<AuthContext.Provider value={auth}><App /></AuthContext.Provider>);
}

describe("the Review tab in the app", () => {
    it("shows the count and opens from the chip", async () => {
        app(["read", "write"]);
        await screen.findByRole("button", { name: "Review (1)" });
        await act(async () => {
            fireEvent.click(screen.getByRole("button", { name: "1 page waiting for review" }));
        });
        expect(screen.getByRole("button", { name: /a-page/ })).toBeDefined();
    });

    it("has no tab, chip or request for a viewer", async () => {
        app(["read"]);
        await waitFor(() => expect(urls).toContain("/sessions"));
        await new Promise((r) => setTimeout(r, 20));
        expect(screen.queryByRole("button", { name: /^Review/ })).toBeNull();
        expect(screen.queryByText(/waiting for review/)).toBeNull();
        expect(asked()).toBe(0);
    });
});

describe("a console left unattended", () => {
    // Every read renews the sign-in session, so polling for ever would stop it timing out.
    it("stops polling after 5 minutes without input, and reads again when used", async () => {
        vi.useFakeTimers();
        renderHook(() => useCandidates(true));
        await tick(0);
        await tick(5 * 60_000);
        const before = asked();
        await tick(60 * 60_000);
        expect(asked()).toBe(before);
        await act(async () => { fireEvent.keyDown(window, { key: "a" }); });
        expect(asked()).toBe(before + 1);
        await tick(20_000);
        expect(asked()).toBe(before + 2);
    });
});

describe("going to Review and back", () => {
    it("keeps the chat as it was", async () => {
        app(["read", "write"]);
        const tab = await screen.findByRole("button", { name: "Review (1)" });
        fireEvent.change(screen.getByPlaceholderText("Ask your wiki..."), { target: { value: "half typed" } });
        await act(async () => { fireEvent.click(tab); });
        await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Chat" })); });
        expect((screen.getByPlaceholderText("Ask your wiki...") as HTMLTextAreaElement).value).toBe("half typed");
    });
});
