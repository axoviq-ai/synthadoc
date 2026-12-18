// @vitest-environment happy-dom
// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Peter White / axoviq.com
import { describe, it, expect, vi, afterEach, beforeEach } from "vitest";
import { render, screen, cleanup, fireEvent, waitFor, act } from "@testing-library/react";
import { useEffect } from "react";
import { AuthGate } from "./AuthGate";
import { useAuth } from "./authContext";
import { apiFetch, setAuthSession } from "./apiFetch";

const reply = (status: number, body: unknown = {}, headers: Record<string, string> = {}) =>
    new Response(JSON.stringify(body), { status, headers });
const me = (name = "ann", mustChange = false, csrf = "t") => reply(200, {
    name, role: "viewer", scopes: ["read"], must_change_password: mustChange, csrf_token: csrf,
});

class FakeChannel {
    static open: FakeChannel[] = [];
    static posted: unknown[] = [];
    onmessage: ((e: { data: unknown }) => void) | null = null;
    constructor() { FakeChannel.open.push(this); }
    postMessage(data: unknown) { FakeChannel.posted.push(data); }
    close() { FakeChannel.open = FakeChannel.open.filter((c) => c !== this); }
}
const otherTabChanged = () => act(async () => { FakeChannel.open.at(-1)!.onmessage!({ data: "changed" }); });

let calls: { url: string; init?: RequestInit }[] = [];
type Answer = Response | Promise<Response>;
function stubFetch(answers: Record<string, Answer[]>) {
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
        calls.push({ url, init });
        const next = answers[url]?.shift();
        if (!next) throw new Error(`offline: ${url}`);
        return next;
    }));
}

let mounts = 0;
let unmounts = 0;
function FakeApp() {
    const { me: user, signOut, openPasswordForm, returnFocusRef } = useAuth();
    useEffect(() => { mounts++; return () => { unmounts++; }; }, []);
    return (
        <div>
            <p>app for {user?.name ?? "anyone"}</p>
            <button onClick={() => { apiFetch("/status").catch(() => {}); }}>request</button>
            <button onClick={() => { signOut(); }}>leave</button>
            <button ref={(el) => { if (returnFocusRef) returnFocusRef.current = el; }} onClick={openPasswordForm}>password</button>
            <textarea className="query-input" aria-label="Ask" />
        </div>
    );
}

const show = () => render(<AuthGate><FakeApp /></AuthGate>);
const type = (label: string, value: string) =>
    fireEvent.change(screen.getByLabelText(label), { target: { value } });
const changeTo = (current: string, next: string, again = next) => {
    type("Current password", current);
    type("New password", next);
    type("New password again", again);
    fireEvent.click(screen.getByRole("button", { name: "Change password" }));
};
const covered = () => screen.queryByRole("status", { name: "Checking your sign-in" });
const appHidden = () => screen.getByText(/app for/).closest("[inert]") !== null;

beforeEach(() => {
    calls = []; mounts = 0; unmounts = 0; FakeChannel.open = []; FakeChannel.posted = [];
    vi.stubGlobal("BroadcastChannel", FakeChannel);
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.useRealTimers(); setAuthSession(null); });

describe("what /auth/me answers", () => {
    it("shows nothing of the app and asks nothing else until it answers", async () => {
        let answer!: (r: Response) => void;
        stubFetch({ "/auth/me": [new Promise<Response>((r) => { answer = r; })] });
        show();
        expect(screen.queryByText(/app for/)).toBeNull();
        expect(calls.map((c) => c.url)).toEqual(["/auth/me"]);
        await act(async () => answer(me()));
        expect(screen.getByText("app for ann")).toBeDefined();
    });

    it("409: the app as it is, enforcement off", async () => {
        stubFetch({ "/auth/me": [reply(409)] });
        show();
        expect(await screen.findByText("app for anyone")).toBeDefined();
    });

    it("401: sign-in, no app", async () => {
        stubFetch({ "/auth/me": [reply(401)] });
        show();
        expect(await screen.findByRole("button", { name: "Sign in" })).toBeDefined();
        expect(screen.queryByText(/app for/)).toBeNull();
    });

    it("429: the wait, and no retry before it ends", async () => {
        vi.useFakeTimers();
        stubFetch({ "/auth/me": [reply(429, {}, { "Retry-After": "7" }), me()] });
        show();
        await act(async () => { await vi.advanceTimersByTimeAsync(0); });
        const retry = screen.getByRole("button", { name: "Retry" }) as HTMLButtonElement;
        expect(screen.getByText(/You can retry in 7 s\./)).toBeDefined();
        expect(retry.disabled).toBe(true);
        await act(async () => { await vi.advanceTimersByTimeAsync(7000); });
        expect(retry.disabled).toBe(false);
        await act(async () => { fireEvent.click(retry); });
        expect(screen.getByText("app for ann")).toBeDefined();
    });

    it("429 again: the second wait is kept too", async () => {
        vi.useFakeTimers();
        const limited = () => reply(429, {}, { "Retry-After": "7" });
        stubFetch({ "/auth/me": [limited(), limited(), me()] });
        show();
        const retry = () => screen.getByRole("button", { name: "Retry" }) as HTMLButtonElement;
        await act(async () => { await vi.advanceTimersByTimeAsync(0); });
        await act(async () => { await vi.advanceTimersByTimeAsync(7000); });
        await act(async () => { fireEvent.click(retry()); });
        expect(calls.filter((c) => c.url === "/auth/me").length).toBe(2);
        expect(retry().disabled).toBe(true);
        await act(async () => { await vi.advanceTimersByTimeAsync(7000); });
        expect(retry().disabled).toBe(false);
    });

    it("anything else: an error with a retry, never the app", async () => {
        stubFetch({ "/auth/me": [reply(500), me()] });
        show();
        fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
        expect(await screen.findByText("app for ann")).toBeDefined();
    });
});

describe("signing in", () => {
    it("says what this is for under the heading, in words that hold for a shared server", async () => {
        stubFetch({ "/auth/me": [reply(401)] });
        show();
        await screen.findByRole("button", { name: "Sign in" });
        const heading = screen.getByRole("heading", { name: "Sign in" });
        expect(heading.nextElementSibling?.textContent).toBe("Sign in to your team's knowledge wiki.");
        expect(document.body.textContent).not.toMatch(/local-first/i);
    });

    it("shows the product and the copyright line but no version, and asks for nothing else", async () => {
        stubFetch({ "/auth/me": [reply(401)] });
        show();
        await screen.findByRole("button", { name: "Sign in" });
        const line = document.querySelector(".about-line")!;
        expect(line.textContent).toMatch(/^Synthadoc · © \d{4}/);
        expect(line.textContent).not.toMatch(/\d+\.\d+\.\d+/);
        expect(screen.getByRole("link", { name: "Source" })).toBeDefined();
        expect(calls.map((c) => c.url)).toEqual(["/auth/me"]);
    });

    it("puts the cursor in the Ask box after signing in", async () => {
        stubFetch({ "/auth/me": [reply(401), me()], "/auth/login": [reply(200)] });
        show();
        await screen.findByRole("button", { name: "Sign in" });
        type("User name", "ann"); type("Password", "right words here");
        fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
        await screen.findByText("app for ann");
        await waitFor(() => expect(document.activeElement).toBe(screen.getByLabelText("Ask")));
    });

    it("shows the failure, keeps the name, and sends one request per submit", async () => {
        stubFetch({ "/auth/me": [reply(401)],
                    "/auth/login": [reply(401, { detail: "Invalid user name or password" })] });
        show();
        await screen.findByRole("button", { name: "Sign in" });
        type("User name", "zoë");
        type("Password", "pässwörd 长");
        const button = screen.getByRole("button", { name: "Sign in" });
        await act(async () => { fireEvent.click(button); fireEvent.click(button); });
        expect(screen.getByRole("alert").textContent).toBe("Invalid user name or password");
        expect((screen.getByLabelText("User name") as HTMLInputElement).value).toBe("zoë");
        const posts = calls.filter((c) => c.url === "/auth/login");
        expect(posts.length).toBe(1);
        expect(JSON.parse(String(posts[0].init?.body))).toEqual({ username: "zoë", password: "pässwörd 长" });
    });

    it("mounts the app and tells the other tabs", async () => {
        stubFetch({ "/auth/me": [reply(401), me()], "/auth/login": [reply(200)] });
        show();
        await screen.findByRole("button", { name: "Sign in" });
        type("User name", "ann");
        type("Password", "secret words here");
        fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
        expect(await screen.findByText("app for ann")).toBeDefined();
        expect(FakeChannel.posted).toEqual(["changed"]);
    });
});

describe("passwords and signing out", () => {
    it("holds a temporary password at the change screen until it is changed", async () => {
        stubFetch({ "/auth/me": [me("ann", true), me("ann", false, "t2")], "/auth/password": [reply(200)] });
        show();
        await screen.findByRole("button", { name: "Change password" });
        expect(screen.queryByText(/app for/)).toBeNull();
        expect(screen.getByRole("button", { name: "Sign out" })).toBeDefined();
        changeTo("old words here", "new words here");
        expect(await screen.findByText("app for ann")).toBeDefined();
    });

    it("checks the repeat and shows the server's refusal", async () => {
        stubFetch({ "/auth/me": [me("ann", true)],
                    "/auth/password": [reply(400, { detail: "Too common" })] });
        show();
        await screen.findByRole("button", { name: "Change password" });
        changeTo("old words here", "new words here", "different");
        expect(screen.getByRole("alert").textContent).toBe("The two new passwords are not the same");
        expect(calls.some((c) => c.url === "/auth/password")).toBe(false);
        changeTo("old words here", "new words here");
        await waitFor(() => expect(screen.getByRole("alert").textContent).toBe("Too common"));
    });

    it("changes it from inside the app without remounting", async () => {
        stubFetch({ "/auth/me": [me(), me("ann", false, "t2")], "/auth/password": [reply(200)] });
        show();
        fireEvent.click(await screen.findByRole("button", { name: "password" }));
        changeTo("old words here", "new words here");
        await waitFor(() => expect(screen.queryByLabelText("Current password")).toBeNull());
        expect([mounts, unmounts]).toEqual([1, 0]);
    });

    it("signs out, unmounting the app", async () => {
        stubFetch({ "/auth/me": [me()], "/auth/logout": [reply(200)] });
        show();
        fireEvent.click(await screen.findByRole("button", { name: "leave" }));
        expect(await screen.findByRole("button", { name: "Sign in" })).toBeDefined();
        await waitFor(() => expect(unmounts).toBe(1));
        expect(FakeChannel.posted).toEqual(["changed"]);
    });

    it("shows no failure for a double click on Sign out, and sends it once", async () => {
        stubFetch({ "/auth/me": [me(), me()], "/auth/logout": [reply(200), reply(401)],
                    "/auth/login": [reply(200)] });
        show();
        const button = await screen.findByRole("button", { name: "leave" });
        await act(async () => { fireEvent.click(button); fireEvent.click(button); });
        expect(calls.filter((c) => c.url === "/auth/logout").length).toBe(1);
        expect(screen.queryByRole("alert")).toBeNull();
    });

    it("shows no failure when the session had already ended", async () => {
        stubFetch({ "/auth/me": [me(), reply(401)], "/auth/logout": [reply(401)] });
        show();
        const button = await screen.findByRole("button", { name: "leave" });
        await act(async () => { fireEvent.click(button); });
        expect(screen.getByRole("button", { name: "Sign in" })).toBeDefined();
        expect(screen.queryByRole("alert")).toBeNull();
    });

    it("says when signing out failed, above the app, and drops it at the next sign-in", async () => {
        stubFetch({ "/auth/me": [me(), reply(401), me()], "/auth/logout": [reply(500, { detail: "Server error" })],
                    "/status": [reply(401)], "/auth/login": [reply(200)] });
        show();
        const button = await screen.findByRole("button", { name: "leave" });
        await act(async () => { fireEvent.click(button); });
        const alert = screen.getByRole("alert");
        expect(alert.textContent).toBe("Sign out failed: Server error");
        expect(alert.closest(".auth-notice")).not.toBeNull();
        await act(async () => { fireEvent.click(screen.getByRole("button", { name: "request" })); });
        type("User name", "ann");
        type("Password", "secret words here");
        await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Sign in" })); });
        expect(screen.queryByRole("alert")).toBeNull();
    });

    it("goes back to the open console when enforcement was turned off before Sign out", async () => {
        stubFetch({ "/auth/me": [me(), reply(409)], "/auth/logout": [reply(409, { detail: "not enabled" })] });
        show();
        const button = await screen.findByRole("button", { name: "leave" });
        await act(async () => { fireEvent.click(button); });
        expect(await screen.findByText("app for anyone")).toBeDefined();
        expect(screen.queryByRole("alert")).toBeNull();
    });

    it("shows sign-in when enforcement was turned on under an open page", async () => {
        stubFetch({ "/auth/me": [reply(409), reply(401)], "/status": [reply(401)] });
        show();
        const button = await screen.findByRole("button", { name: "request" });
        await act(async () => { fireEvent.click(button); });
        expect(await screen.findByRole("button", { name: "Sign in" })).toBeDefined();
        await waitFor(() => expect(unmounts).toBe(1));
    });

    it("returns to sign-in when a request is refused with 401", async () => {
        stubFetch({ "/auth/me": [me(), reply(401)], "/status": [reply(401)] });
        show();
        fireEvent.click(await screen.findByRole("button", { name: "request" }));
        expect(await screen.findByRole("button", { name: "Sign in" })).toBeDefined();
        await waitFor(() => expect(unmounts).toBe(1));
    });

    it("keeps the app when a request fails on the network", async () => {
        stubFetch({ "/auth/me": [me()] });
        show();
        const button = await screen.findByRole("button", { name: "request" });
        await act(async () => { fireEvent.click(button); });
        expect(screen.getByText("app for ann")).toBeDefined();
    });
});

describe("another tab changed the session", () => {
    async function mounted(...answers: Answer[]) {
        stubFetch({ "/auth/me": [me(), ...answers] });
        show();
        await screen.findByText("app for ann");
    }

    it("covers the app until /auth/me confirms the same user, without remounting", async () => {
        let answer!: (r: Response) => void;
        await mounted(new Promise<Response>((r) => { answer = r; }));
        await otherTabChanged();
        expect(covered()).not.toBeNull();
        expect(appHidden()).toBe(true);
        await act(async () => answer(me("ann", false, "t2")));
        expect(covered()).toBeNull();
        expect(appHidden()).toBe(false);
        expect([mounts, unmounts]).toEqual([1, 0]);
    });

    it("keeps a half-filled password form through another tab's change", async () => {
        await mounted(me("ann", false, "t2"), me("bob", false, "t3"));
        fireEvent.click(screen.getByRole("button", { name: "password" }));
        type("Current password", "half typed");
        await otherTabChanged();
        expect((screen.getByLabelText("Current password") as HTMLInputElement).value).toBe("half typed");
        await otherTabChanged();                      // someone else now: their form starts empty
        expect(screen.queryByDisplayValue("half typed")).toBeNull();
        expect(screen.getByText("app for bob")).toBeDefined();
        expect(screen.queryByText("app for ann")).toBeNull();   // nothing of the old user stays
    });

    it("remounts for another user", async () => {
        await mounted(me("bob", false, "t2"));
        await otherTabChanged();
        expect(screen.getByText("app for bob")).toBeDefined();
        expect([mounts, unmounts]).toEqual([2, 1]);
    });

    it.each([[429], [500]])("stays covered when the re-check fails with %i", async (status) => {
        await mounted(reply(status, {}, { "Retry-After": "5" }), me());
        await otherTabChanged();
        expect(document.querySelector(".auth-cover")).not.toBeNull();   // a cover, but not labelled "Checking"
        expect(covered()).toBeNull();
        expect(appHidden()).toBe(true);
        expect(screen.getByRole("button", { name: "Retry" })).toBeDefined();
    });

    it("shows sign-in when there is no session any more", async () => {
        await mounted(reply(401));
        await otherTabChanged();
        expect(screen.getByRole("button", { name: "Sign in" })).toBeDefined();
    });

    it("leaves the forced-change screen when the password was changed there", async () => {
        stubFetch({ "/auth/me": [me("ann", true), me("ann", false, "t2")] });
        show();
        await screen.findByRole("button", { name: "Change password" });
        await otherTabChanged();
        expect(screen.getByText("app for ann")).toBeDefined();
    });
});


describe("while /auth/me is pending and when it cannot be read", () => {
    it("says it is checking, not a blank page, and still mounts no app", async () => {
        stubFetch({ "/auth/me": [new Promise<Response>(() => {})] });
        show();
        expect(screen.getByText("Checking your sign-in…").closest("[role=status]")).not.toBeNull();
        expect(screen.queryByText(/app for/)).toBeNull();
        expect(calls.map((c) => c.url)).toEqual(["/auth/me"]);
    });

    it("an unreadable answer says what to do and puts the cursor on Retry", async () => {
        stubFetch({ "/auth/me": [reply(503)] });
        show();
        const retry = await screen.findByRole("button", { name: "Retry" });
        expect(screen.getByText("Cannot reach the Synthadoc server. Check that it is running, then try again.")).toBeDefined();
        await waitFor(() => expect(document.activeElement).toBe(retry));
    });

    it("counts the wait down once a second and opens Retry at zero", async () => {
        vi.useFakeTimers();
        stubFetch({ "/auth/me": [reply(429, {}, { "Retry-After": "3" })] });
        show();
        await act(async () => { await vi.advanceTimersByTimeAsync(0); });
        const retry = screen.getByRole("button", { name: "Retry" }) as HTMLButtonElement;
        expect(screen.getByText("Too many attempts from this address. You can retry in 3 s.")).toBeDefined();
        await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
        expect(screen.getByText(/You can retry in 2 s\./)).toBeDefined();
        expect(retry.disabled).toBe(true);
        await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
        expect(retry.disabled).toBe(false);
    });

    it.each([
        ["missing", undefined, 60], ["zero", "0", 60], ["negative", "-5", 60], ["text", "soon", 60],
        ["a whole day", "86400", 300],
    ])("a Retry-After that is %s gives a sane wait", async (_name, header, shown) => {
        vi.useFakeTimers();
        stubFetch({ "/auth/me": [reply(429, {}, header === undefined ? {} : { "Retry-After": header })] });
        show();
        await act(async () => { await vi.advanceTimersByTimeAsync(0); });
        expect(screen.getByText(`Too many attempts from this address. You can retry in ${shown} s.`)).toBeDefined();
        expect(document.body.textContent).not.toMatch(/NaN/);
    });
});

describe("the forced password screen", () => {
    it("says who is signed in, puts the cursor on Current password and offers Sign out", async () => {
        stubFetch({ "/auth/me": [me("ann", true)] });
        show();
        const current = await screen.findByLabelText("Current password");
        expect(screen.getByText("ann", { selector: "strong" })).toBeDefined();
        expect(screen.getByText(/Signed in as/)).toBeDefined();
        await waitFor(() => expect(document.activeElement).toBe(current));
        expect(screen.getByRole("button", { name: "Sign out" })).toBeDefined();
    });
});


describe("the change-password dialog", () => {
    const openDialog = async () => {
        stubFetch({ "/auth/me": [me("ann"), me("ann", false, "t2")], "/auth/password": [reply(200)] });
        show();
        await screen.findByText("app for ann");
        fireEvent.click(screen.getByRole("button", { name: "password" }));
        return screen.getByRole("dialog", { name: "Change password" });
    };

    it("is a modal dialog with a name, and the app behind it cannot be reached", async () => {
        const dialog = await openDialog();
        expect(dialog.getAttribute("aria-modal")).toBe("true");
        expect(appHidden()).toBe(true);
        fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
        expect(screen.queryByRole("dialog")).toBeNull();
        expect(appHidden()).toBe(false);
    });

    it("puts the cursor on Current password when it opens", async () => {
        await openDialog();
        await waitFor(() => expect(document.activeElement).toBe(screen.getByLabelText("Current password")));
    });

    it("Escape and Cancel close it and put the cursor back on the control that opened it", async () => {
        const dialog = await openDialog();
        fireEvent.keyDown(dialog, { key: "Escape" });
        expect(screen.queryByRole("dialog")).toBeNull();
        await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("button", { name: "password" })));
        (document.activeElement as HTMLElement).blur();
        fireEvent.click(screen.getByRole("button", { name: "password" }));
        fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
        await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("button", { name: "password" })));
    });

    it("ignores a press on the backdrop: a half-typed form is not lost to a stray click", async () => {
        const dialog = await openDialog();
        type("New password", "half typed");
        fireEvent.click(dialog);
        expect(screen.getByRole("dialog")).toBeDefined();
        expect((screen.getByLabelText("New password") as HTMLInputElement).value).toBe("half typed");
    });

    it("after a change, gives the cursor back and says so politely", async () => {
        await openDialog();
        changeTo("old words here", "new words here");
        await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
        await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("button", { name: "password" })));
        const status = screen.getByText("Password changed");
        expect(status.getAttribute("aria-live")).toBe("polite");
    });
});


describe("what a screen reader hears while waiting", () => {
    it("is told the wait in seconds once, as an alert, and told again when Retry opens", async () => {
        vi.useFakeTimers();
        stubFetch({ "/auth/me": [reply(429, {}, { "Retry-After": "3" })] });
        show();
        await act(async () => { await vi.advanceTimersByTimeAsync(0); });
        expect(screen.getByRole("alert").textContent).toBe("Too many attempts from this address. You can retry in 3 seconds.");
        expect(screen.queryByText("You can retry now.")).toBeNull();
        await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
        expect(screen.getByText("You can retry now.").closest("[role=status]")).not.toBeNull();
        expect(screen.getByRole("alert").textContent).toContain("3 seconds");   // unchanged: no per-second chatter
    });

    it("a re-check that is limited is not wrapped in a 'Checking your sign-in' status", async () => {
        stubFetch({ "/auth/me": [me("ann"), reply(429, {}, { "Retry-After": "9" })] });
        show();
        await screen.findByText("app for ann");
        await otherTabChanged();
        await screen.findByRole("button", { name: "Retry" });
        expect(screen.queryByRole("status", { name: "Checking your sign-in" })).toBeNull();
    });
});
