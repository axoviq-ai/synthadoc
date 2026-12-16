// @vitest-environment happy-dom
// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Peter White / axoviq.com
import { describe, it, expect, vi, afterEach } from "vitest";
import { render, screen, cleanup, fireEvent, act } from "@testing-library/react";
import { AuthContext, type Auth } from "../auth/authContext";
import { ReviewView } from "./ReviewView";
import type { Candidate, CandidatePage } from "./reviewApi";

const ITEM: Candidate = { slug: "edvac", title: "The EDVAC Report", confidence: "medium",
                          created: "2026-12-12T18:50:33", replaces_existing: false };
const PAGE: CandidatePage = { ...ITEM, body: "# Heading\n\nVacuum tubes.", version: "v1",
                              sources: ["https://example.com/video", "raw_sources/notes.txt"] };
const ASK = "Only an operator or admin can promote or discard. Ask one of them.";

type Call = { url: string; method: string; body?: string };
let calls: Call[] = [];
const onChanged = vi.fn();

function stub(routes: Record<string, (() => Response)[]>) {
    calls = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
        calls.push({ url, method: init?.method ?? "GET", body: init?.body as string | undefined });
        const next = routes[url]?.shift();
        if (!next) throw new Error(`unexpected ${url}`);
        return next();
    }));
}
const json = (body: unknown, status = 200) => () => new Response(JSON.stringify(body), { status });

function show(scopes: string[] | null = null, candidates = [ITEM]) {
    const auth: Auth = {
        me: scopes && { name: "ann", role: "r", scopes, mustChangePassword: false },
        signOut: async () => {}, openPasswordForm: () => {},
    };
    return render(
        <AuthContext.Provider value={auth}>
            <ReviewView candidates={candidates} onChanged={onChanged} />
        </AuthContext.Provider>);
}
const press = async (name: string | RegExp) => {
    await act(async () => { fireEvent.click(screen.getByRole("button", { name })); });
};
const posts = () => calls.filter((c) => c.method === "POST");

afterEach(() => { cleanup(); vi.unstubAllGlobals(); onChanged.mockReset(); });

describe("ReviewView", () => {
    it("says when nothing is waiting", () => {
        stub({});
        show(null, []);
        expect(screen.getByText("No pages are waiting for review.")).toBeDefined();
    });

    it("lists pages and opens one with its details, links and text", async () => {
        stub({ "/candidates/edvac": [json(PAGE)] });
        show();
        expect(screen.queryByText("Replaces an existing page")).toBeNull();
        await press(/The EDVAC Report/);
        expect(screen.getByRole("heading", { name: "Heading" })).toBeDefined();
        expect(screen.getByText("Vacuum tubes.")).toBeDefined();
        const link = screen.getByRole("link", { name: "https://example.com/video" });
        expect(link.getAttribute("rel")).toBe("noopener noreferrer");
        expect(screen.getByText("raw_sources/notes.txt").closest("a")).toBeNull();
        expect(document.body.textContent).toContain("medium");
    });

    it("shows a source exactly as the server sends it, never adding back a secret", async () => {
        const masked = "https://example.com/v?api_key=[REDACTED]";
        stub({ "/candidates/edvac": [json({ ...PAGE, sources: [masked] })] });
        show();
        await press(/The EDVAC Report/);
        const link = screen.getByRole("link", { name: masked });
        expect(link.getAttribute("href")).toBe(masked);
    });

    it("moves to the page that was opened, so a long list does not hide it", async () => {
        const scrolled: Element[] = [];
        Element.prototype.scrollIntoView = function () { scrolled.push(this); };
        stub({ "/candidates/edvac": [json(PAGE)] });
        show();
        await press(/The EDVAC Report/);
        const heading = screen.getByRole("heading", { name: "The EDVAC Report" });
        expect(document.activeElement).toBe(heading);
        expect(scrolled).toContain(heading.closest("article"));
    });

    it("shows a refusal beside the buttons that caused it", async () => {
        stub({ "/candidates/edvac": [json(PAGE)] });
        show(["read", "write"]);
        await press(/The EDVAC Report/);
        await press("Promote");
        expect(screen.getByRole("alert").closest("article")).not.toBeNull();
    });

    it("marks a page that replaces an existing one", () => {
        stub({});
        show(null, [{ ...ITEM, replaces_existing: true }]);
        expect(screen.getByText("Replaces an existing page")).toBeDefined();
    });

    it("promotes a new page at once, sending the version that was read", async () => {
        stub({ "/candidates/edvac": [json(PAGE)], "/candidates/edvac/promote": [json({})] });
        show();
        await press(/The EDVAC Report/);
        await press("Promote");
        expect(posts()).toEqual([{ url: "/candidates/edvac/promote", method: "POST",
                                   body: JSON.stringify({ version: "v1" }) }]);
        expect(onChanged).toHaveBeenCalledTimes(1);
        expect(screen.queryByText("Vacuum tubes.")).toBeNull();
    });

    it.each([["Discard", false, "discard"], ["Promote", true, "promote"]])(
        "asks before %s when that loses text", async (label, replaces, action) => {
            stub({ "/candidates/edvac": [json({ ...PAGE, replaces_existing: replaces })],
                   [`/candidates/edvac/${action}`]: [json({})] });
            show();
            await press(/The EDVAC Report/);
            await press(label);
            expect(posts()).toEqual([]);
            await press("Cancel");
            expect(screen.queryByRole("button", { name: "Confirm" })).toBeNull();
            await press(label);
            await press("Confirm");
            expect(posts().length).toBe(1);
        });

    it("tells a contributor to ask, and sends nothing", async () => {
        stub({ "/candidates/edvac": [json(PAGE)] });
        show(["read", "write"]);
        await press(/The EDVAC Report/);
        await press("Promote");
        expect(screen.getByRole("alert").textContent).toBe(ASK);
        await press("Discard");
        expect(screen.queryByRole("button", { name: "Confirm" })).toBeNull();
        expect(posts()).toEqual([]);
    });

    it("says a page was already handled when it is gone", async () => {
        stub({ "/candidates/edvac": [json(PAGE)],
               "/candidates/edvac/promote": [json({ detail: "not found" }, 404)] });
        show();
        await press(/The EDVAC Report/);
        await press("Promote");
        expect(screen.getByRole("alert").textContent).toBe("This page was already handled.");
        expect(onChanged).toHaveBeenCalledTimes(1);
        expect(screen.queryByText("Vacuum tubes.")).toBeNull();
    });

    it("says so when the page is gone before it opens", async () => {
        stub({ "/candidates/edvac": [json({ detail: "not found" }, 404)] });
        show();
        await press(/The EDVAC Report/);
        expect(screen.getByRole("alert").textContent).toBe("This page was already handled.");
        expect(onChanged).toHaveBeenCalledTimes(1);
    });

    it("shows the new text when the page changed since it was read", async () => {
        stub({ "/candidates/edvac": [json(PAGE), json({ ...PAGE, body: "Newer text.", version: "v2" })],
               "/candidates/edvac/promote": [json({ detail: "This page changed since you opened it." }, 409)] });
        show();
        await press(/The EDVAC Report/);
        await press("Promote");
        expect(screen.getByRole("alert").textContent).toBe("This page changed since you opened it.");
        expect(screen.getByText("Newer text.")).toBeDefined();
    });

    it("reports another failure and keeps the page open", async () => {
        stub({ "/candidates/edvac": [json(PAGE)], "/candidates/edvac/promote": [json({}, 500)] });
        show();
        await press(/The EDVAC Report/);
        await press("Promote");
        expect(screen.getByRole("alert").textContent).toBe("HTTP 500");
        expect(screen.getByText("Vacuum tubes.")).toBeDefined();
    });

    it("renders hostile markdown inert", async () => {
        const body = '<script>alert(1)</script>\n\n<img src=x onerror=alert(1)>\n\n'
            + "[click](javascript:alert(1))\n\n[data](data:text/html,x)\n\n[vb](vbscript:msgbox)\n\n"
            + "![pixel](https://tracker.example/p.png)";
        stub({ "/candidates/edvac": [json({ ...PAGE, body })] });
        show();
        await press(/The EDVAC Report/);
        expect(document.querySelector("script")).toBeNull();
        expect(document.querySelector("img")).toBeNull();
        expect([...document.querySelectorAll("a")].map((a) => a.getAttribute("href") ?? "")
            // Only what is known to be safe, so no scheme that runs code needs naming.
            .filter((h) => h !== "" && !/^https?:/i.test(h))).toEqual([]);
    });

    it("sends one request for a double click on Promote", async () => {
        stub({ "/candidates/edvac": [json(PAGE)], "/candidates/edvac/promote": [json({})] });
        show();
        await press(/The EDVAC Report/);
        const button = screen.getByRole("button", { name: "Promote" });
        await act(async () => { fireEvent.click(button); fireEvent.click(button); });
        expect(posts().length).toBe(1);
    });
});

describe("switching pages", () => {
    const OTHER = { ...ITEM, slug: "atanasoff", title: "Atanasoff" };
    const OTHER_PAGE: CandidatePage = { ...PAGE, ...OTHER, body: "Other text.", version: "v2" };
    /** A response that arrives when the test says so. */
    function later() {
        let arrive!: (r: () => Response) => void;
        const promise = new Promise<() => Response>((r) => { arrive = r; });
        return { promise, arrive };
    }
    function stubSlow(routes: Record<string, (Promise<() => Response> | (() => Response))[]>) {
        calls = [];
        vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
            calls.push({ url, method: init?.method ?? "GET", body: init?.body as string | undefined });
            const next = routes[url]?.shift();
            if (!next) throw new Error(`unexpected ${url}`);
            return (await next)();
        }));
    }

    it("offers nothing to press on the old page while the next one is loading", async () => {
        const slow = later();
        stubSlow({ "/candidates/edvac": [json(PAGE)], "/candidates/atanasoff": [slow.promise] });
        show(null, [ITEM, OTHER]);
        await press(/The EDVAC Report/);
        await press(/Atanasoff/);
        expect(screen.queryByRole("button", { name: "Discard" })).toBeNull();
        expect(screen.queryByRole("button", { name: "Promote" })).toBeNull();
        await act(async () => slow.arrive(json(OTHER_PAGE)));
        expect(screen.queryByRole("button", { name: "Confirm" })).toBeNull();
        expect(posts()).toEqual([]);
    });

    it("does not close or blame the page on screen for a slow result of another", async () => {
        for (const status of [200, 500]) {
            const slow = later();
            stubSlow({ "/candidates/edvac": [json(PAGE)], "/candidates/atanasoff": [json(OTHER_PAGE)],
                       "/candidates/edvac/promote": [slow.promise] });
            show(null, [ITEM, OTHER]);
            await press(/The EDVAC Report/);
            await press("Promote");
            await press(/Atanasoff/);
            await act(async () => slow.arrive(json({}, status)));
            expect(screen.getByText("Other text.")).toBeDefined();
            if (status === 500) expect(screen.getByRole("alert").textContent).toBe("The EDVAC Report: HTTP 500");
            else expect(screen.queryByRole("alert")).toBeNull();
            expect((screen.getByRole("button", { name: "Promote" }) as HTMLButtonElement).disabled).toBe(false);
            cleanup();
        }
        expect(onChanged).toHaveBeenCalledTimes(1);
    });
});

describe("after a promotion", () => {
    it.each([["Promote", "promote", 1], ["Discard", "discard", 0]])(
        "%s reports promotions only", async (button, action, times) => {
            const onPromoted = vi.fn();
            stub({ "/candidates/edvac": [json(PAGE)], [`/candidates/edvac/${action}`]: [json({})] });
            render(<ReviewView candidates={[ITEM]} onChanged={onChanged} onPromoted={onPromoted} />);
            await press(/The EDVAC Report/);
            await press(button);
            if (action === "discard") await press("Confirm");
            expect(onChanged).toHaveBeenCalledTimes(1);
            expect(onPromoted).toHaveBeenCalledTimes(times);
        });
});

describe("a long list", () => {
    const many = Array.from({ length: 120 }, (_, i) =>
        ({ ...ITEM, slug: `page-${String(i + 1).padStart(3, "0")}`, title: `Title ${i + 1}` }));
    const rows = () => document.querySelectorAll(".review-item").length;
    const filter = (text: string) =>
        fireEvent.change(screen.getByRole("searchbox", { name: "Filter pages" }), { target: { value: text } });

    it("shows 50 at a time", async () => {
        show(null, many);
        expect(rows()).toBe(50);
        expect(screen.getByText("1–50 of 120")).toBeDefined();
        await press("Next");
        await press("Next");
        expect(rows()).toBe(20);
        expect(screen.getByText("101–120 of 120")).toBeDefined();
        expect((screen.getByRole("button", { name: "Next" }) as HTMLButtonElement).disabled).toBe(true);
    });

    it("filters by title or slug and goes back to the first page", async () => {
        show(null, many);
        await press("Next");
        filter("page-11");                                  // page-110 … page-119
        expect(rows()).toBe(10);
        filter("TITLE 7");
        expect(rows()).toBe(11);                            // 7 and 70–79
        filter("nothing like this");
        expect(screen.getByText("No page matches.")).toBeDefined();
    });

    it("steps back when the last page empties", async () => {
        const view = show(null, many.slice(0, 51));
        await press("Next");
        expect(rows()).toBe(1);
        view.rerender(<ReviewView candidates={many.slice(0, 50)} onChanged={onChanged} />);
        expect(rows()).toBe(50);
    });

    it("has no paging controls for a short list", () => {
        show();
        expect(screen.queryByRole("button", { name: "Next" })).toBeNull();
        expect(screen.queryByRole("searchbox")).toBeNull();
    });
});
