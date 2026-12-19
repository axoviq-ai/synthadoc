// @vitest-environment happy-dom
// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Peter White / axoviq.com
import { describe, it, expect, vi, afterEach, beforeEach } from "vitest";
import { render, screen, cleanup, fireEvent } from "@testing-library/react";
import { Sidebar } from "./Sidebar";
import type { SessionSummary } from "../useSessions";

beforeEach(() => vi.stubGlobal("fetch", vi.fn(() => Promise.reject(new Error("offline")))));
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const session = (over: Partial<SessionSummary> = {}): SessionSummary => ({
    session_id: "s1", mode: "POWER_USER", first_q: "What is a transformer?", last_active: new Date().toISOString(),
    turn_count: 3, questions: ["What is a transformer?", "And attention?", "And positional encoding?"], ...over,
} as SessionSummary);

function show(sessions: SessionSummary[], onSelectSession = vi.fn(), onClose = vi.fn(), onNewRun = vi.fn(), busy = false) {
    const view = render(<Sidebar wikiName="w" connected sessions={sessions} activeSessionId={null}
                                 onSelectSession={onSelectSession} onNewRun={onNewRun} resolvedDark
                                 open={false} onClose={onClose} busy={busy} />);
    return { onSelectSession, onClose, onNewRun, ...view };
}

describe("session rows are buttons the keyboard can reach", () => {
    it("the first question of a session is a button that selects it", () => {
        const { onSelectSession } = show([session()]);
        fireEvent.click(screen.getByRole("button", { name: /What is a transformer\?/ }));
        expect(onSelectSession).toHaveBeenCalledWith("s1", "POWER_USER");
    });

    it("a session with one question has a button too", () => {
        const { onSelectSession } = show([session({ session_id: "s2", turn_count: 1, questions: ["Only one"], first_q: "Only one" })]);
        fireEvent.click(screen.getByRole("button", { name: /Only one/ }));
        expect(onSelectSession).toHaveBeenCalledWith("s2", "POWER_USER");
    });

    it("the later questions are buttons once the session is expanded", () => {
        const { onSelectSession } = show([session()]);
        fireEvent.click(screen.getByRole("button", { name: "Expand" }));
        fireEvent.click(screen.getByRole("button", { name: /And attention\?/ }));
        expect(onSelectSession).toHaveBeenCalledWith("s1", "POWER_USER");
    });

    it("does not put a button inside a button", () => {
        const { container } = show([session()]);
        fireEvent.click(screen.getByRole("button", { name: "Expand" }));
        expect(container.querySelectorAll("button button")).toHaveLength(0);
    });

    it("does not select the session when only the expand control is pressed", () => {
        const { onSelectSession } = show([session()]);
        fireEvent.click(screen.getByRole("button", { name: "Expand" }));
        expect(onSelectSession).not.toHaveBeenCalled();
    });
});


describe("the drawer closes when something is chosen", () => {
    it("choosing a session, a later question or New Run all close it", () => {
        const { onClose, onNewRun } = show([session()]);
        fireEvent.click(screen.getByRole("button", { name: /What is a transformer\?/ }));
        expect(onClose).toHaveBeenCalledTimes(1);
        fireEvent.click(screen.getByRole("button", { name: "Expand" }));
        fireEvent.click(screen.getByRole("button", { name: /And attention\?/ }));
        expect(onClose).toHaveBeenCalledTimes(2);
        fireEvent.click(screen.getByRole("button", { name: /New Run/ }));
        expect(onNewRun).toHaveBeenCalledTimes(1);
        expect(onClose).toHaveBeenCalledTimes(3);
    });

    it("is the navigation target of the menu button and shows open or closed", () => {
        const { container, rerender } = show([session()]);
        const aside = container.querySelector("aside")!;
        expect(aside.id).toBe("sidebar");
        expect(aside.classList.contains("sidebar-open")).toBe(false);
        rerender(<Sidebar wikiName="w" connected sessions={[]} activeSessionId={null} onSelectSession={() => {}}
                          onNewRun={() => {}} resolvedDark open onClose={() => {}} />);
        expect(aside.classList.contains("sidebar-open")).toBe(true);
    });
});

describe("while the chat is working", () => {
    it("recent runs and New Run cannot be used, so the running answer is not lost", () => {
        const { onSelectSession, onNewRun } = show([session()], vi.fn(), vi.fn(), vi.fn(), true);
        const row = screen.getByRole("button", { name: /What is a transformer\?/ });
        const fresh = screen.getByRole("button", { name: /New Run/ });
        expect((row as HTMLButtonElement).disabled).toBe(true);
        expect((fresh as HTMLButtonElement).disabled).toBe(true);
        fireEvent.click(row);
        fireEvent.click(fresh);
        expect(onSelectSession).not.toHaveBeenCalled();
        expect(onNewRun).not.toHaveBeenCalled();
        expect(row.getAttribute("title")).toMatch(/finish/i);
    });

    it("they work again once it is done", () => {
        show([session()], vi.fn(), vi.fn(), vi.fn(), false);
        expect((screen.getByRole("button", { name: /What is a transformer\?/ }) as HTMLButtonElement).disabled).toBe(false);
    });

    it("marks another person's run as read-only", () => {
        show([session({ mine: false })]);
        expect(screen.getByText(/read only/i)).toBeTruthy();
    });
});
