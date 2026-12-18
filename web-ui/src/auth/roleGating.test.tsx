// @vitest-environment happy-dom
// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Peter White / axoviq.com
import { describe, it, expect, vi, afterEach } from "vitest";
import { render, screen, cleanup, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { AuthContext, type Auth } from "./authContext";
import { GraphSidebar } from "../components/GraphSidebar";
import { MessageBubble } from "../components/MessageBubble";
import App from "../App";
import type { Me } from "./authApi";

const SCOPES: Record<string, string[]> = {
    viewer: ["read"], contributor: ["read", "write"], operator: ["operate", "read", "write"],
};
const user = (role: string): Me => ({ name: "ann", role, scopes: SCOPES[role], mustChangePassword: false });

function within(me: Me | null, node: ReactNode, extra: Partial<Auth> = {}) {
    const auth: Auth = { me, signOut: async () => {}, openPasswordForm: () => {}, ...extra };
    return render(<AuthContext.Provider value={auth}>{node}</AuthContext.Provider>);
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

// who, may they ingest, may they run maintenance
const ROWS: [string, Me | null, boolean, boolean][] = [
    ["viewer", user("viewer"), false, false],
    ["contributor", user("contributor"), true, false],
    ["operator", user("operator"), true, true],
    ["no enforcement", null, true, true],
];

describe.each(ROWS)("%s", (_name, me, mayIngest, mayMaintain) => {
    it("graph sidebar: the maintenance block", () => {
        within(me, <GraphSidebar node={{ slug: "a", title: "A", type: "concept", state: "active", cluster_id: 0 }}
                                 clusterColor="#000" clusterName="c" edges={[]} totalNodes={1}
                                 onAsk={vi.fn()} onClose={vi.fn()} />);
        expect(screen.queryByText("↻ Re-ingest this page") !== null).toBe(mayMaintain);
        expect(screen.queryByText("⚑ Scan for broken wikilinks") !== null).toBe(mayMaintain);
        expect(screen.queryByText("Maintenance:") !== null).toBe(mayMaintain);
        expect(screen.getByText("Ask about this →")).toBeDefined();
    });

    it("knowledge gap: the suggestions stay, the button needs write", () => {
        within(me, <MessageBubble msg={{ id: "1", role: "assistant", text: "t",
                                         gapSuggestions: ["https://example.com/x"] }} />);
        expect(screen.getByTitle("https://example.com/x")).toBeDefined();
        expect(document.querySelector(".gap-enrich-btn") !== null).toBe(mayIngest);
        expect(screen.queryByText(/Click to ingest/) !== null).toBe(mayIngest);
    });

    it("the maintenance pre-fill is only asked for with operate", async () => {
        const urls: string[] = [];
        vi.stubGlobal("fetch", vi.fn(async (url: string) => {
            urls.push(url);
            const body = url === "/sessions"
                ? { session_id: "s", mode: "POWER_USER", initial_hints: [] }
                : url.startsWith("/sessions?") ? [] : {};
            return new Response(JSON.stringify(body));
        }));
        within(me, <App />);
        await waitFor(() => expect(urls).toContain("/sessions"));
        await new Promise((r) => setTimeout(r, 20));
        expect(urls.includes("/lifecycle/status")).toBe(mayMaintain);
    });
});

describe("the account bar in the app", () => {
    const stub = () => vi.stubGlobal("fetch", vi.fn(async (url: string) => {
        const body = url === "/sessions" ? { session_id: "s", mode: "POWER_USER", initial_hints: [] }
            : url.startsWith("/sessions?") ? [] : {};
        return new Response(JSON.stringify(body));
    }));

    it("is in the top bar for a signed-in user, with the theme toggle still there", async () => {
        stub();
        within(user("operator"), <App />);
        await waitFor(() => expect(document.querySelector(".tab-nav .account-bar")).not.toBeNull());
        expect(document.querySelector(".tab-nav .theme-toggle")).not.toBeNull();
    });

    it("is not there with enforcement off, and the theme toggle stays", async () => {
        stub();
        within(null, <App />);
        await waitFor(() => expect(document.querySelector(".tab-nav .theme-toggle")).not.toBeNull());
        expect(document.querySelector(".account-bar")).toBeNull();
    });
});

describe.each(ROWS)("%s: draft pages", (_name, me, _mayIngest, mayMaintain) => {
    it("the reminder to run lint needs operate", async () => {
        const urls: string[] = [];
        vi.stubGlobal("fetch", vi.fn(async (url: string) => {
            urls.push(url);
            const body = url === "/sessions" ? { session_id: "s", mode: "POWER_USER", initial_hints: [] }
                : url.startsWith("/sessions?") || url.startsWith("/candidates") ? []
                : url === "/lifecycle/drafts" ? { count: 2 } : {};
            return new Response(JSON.stringify(body));
        }));
        within(me, <App />);
        await waitFor(() => expect(urls).toContain("/sessions"));
        if (mayMaintain) {
            expect(await screen.findByRole("button", { name: "2 draft pages: run lint and report" })).toBeDefined();
            await waitFor(() => expect((screen.getByRole("textbox") as HTMLTextAreaElement).value)
                .toBe("Run lint and report — 2 draft pages to publish"));
        } else {
            expect(screen.queryByText(/draft page/)).toBeNull();
            expect(urls).not.toContain("/lifecycle/drafts");
        }
    });
});
