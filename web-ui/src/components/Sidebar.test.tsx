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

function show(sessions: SessionSummary[], onSelectSession = vi.fn()) {
    const view = render(<Sidebar wikiName="w" connected sessions={sessions} activeSessionId={null}
                                 onSelectSession={onSelectSession} onNewRun={() => {}} resolvedDark />);
    return { onSelectSession, ...view };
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
