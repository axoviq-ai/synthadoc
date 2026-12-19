// @vitest-environment happy-dom
// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Peter W. / axoviq.com
import { describe, it, expect, vi, afterEach } from "vitest";
import { render, screen, fireEvent, cleanup } from "@testing-library/react";

const send = vi.fn();
let streaming = false;
let messages: { id?: string; role: string; content?: string; text?: string; job?: { id: string; kind: string } }[] = [];
let onJobStartedArg: ((job: { id: string; kind: string }) => void) | undefined;
const track = vi.fn();
vi.mock("../useJobFollowUp", () => ({ useJobFollowUp: () => ({ track }) }));
const lines: never[] = [];        // the same list each render, as the real hook gives
vi.mock("../useQueryStream", () => ({
    useQueryStream: (...args: unknown[]) => ({
        appendMessage: vi.fn(),
        ...(onJobStartedArg = args[5] as typeof onJobStartedArg, {}),
        messages, streaming, error: null, send,
        progressLines: lines, pendingConfirm: null, setPendingConfirm: vi.fn(),
    }),
}));

import { ChatWindow } from "./ChatWindow";

afterEach(() => { cleanup(); send.mockClear(); track.mockClear(); streaming = false; messages = []; });

function renderChat(onOwnQuestion: () => void) {
    render(<ChatWindow sessionId="s1" mode="POWER_USER" hints={["Who is Grace Hopper and what are they known for?"]}
                       onHints={vi.fn()} wikiName="demo" injectedQuery={null} onInjected={vi.fn()}
                       onQuerySent={vi.fn()} onOwnQuestion={onOwnQuestion} showTip={false}
                       initialMessages={[]} resolvedDark={false} />);
}

describe("ChatWindow", () => {
    it("reports a typed question, so pinned graph suggestions give way", () => {
        const onOwnQuestion = vi.fn();
        renderChat(onOwnQuestion);
        const box = screen.getByPlaceholderText("Ask your wiki...");
        fireEvent.change(box, { target: { value: "Plankalkul" } });
        fireEvent.keyDown(box, { key: "Enter" });
        expect(send).toHaveBeenCalledWith("Plankalkul", expect.anything(), expect.anything(), expect.anything());
        expect(onOwnQuestion).toHaveBeenCalledTimes(1);
    });

    it("does not report a suggestion sent as-is as the user's own question", () => {
        const onOwnQuestion = vi.fn();
        renderChat(onOwnQuestion);
        fireEvent.click(screen.getByText("Who is Grace Hopper and what are they known for?"));   // fills the box
        fireEvent.keyDown(screen.getByPlaceholderText("Ask your wiki..."), { key: "Enter" });
        expect(send).toHaveBeenCalledWith("Who is Grace Hopper and what are they known for?",
                                          expect.anything(), expect.anything(), expect.anything());
        expect(onOwnQuestion).not.toHaveBeenCalled();
    });

    it("reports an edited suggestion as the user's own question", () => {
        const onOwnQuestion = vi.fn();
        renderChat(onOwnQuestion);
        fireEvent.click(screen.getByText("Who is Grace Hopper and what are they known for?"));
        const box = screen.getByPlaceholderText("Ask your wiki...");
        fireEvent.change(box, { target: { value: "What did Grace Hopper build in 1952?" } });
        fireEvent.keyDown(box, { key: "Enter" });
        expect(onOwnQuestion).toHaveBeenCalledTimes(1);
    });
});

describe("ChatWindow: pages waiting for review", () => {
    const show = (waitingForReview: number, onOpenReview = vi.fn()) => {
        render(<ChatWindow sessionId="s1" mode="POWER_USER" hints={[]} onHints={vi.fn()} wikiName="w"
                           injectedQuery={null} onInjected={vi.fn()} onQuerySent={vi.fn()} showTip={false}
                           pendingPrompt={null} onPendingPromptConsumed={vi.fn()}
                           onConfirmDecision={vi.fn()} onScopedEditConfirmDecision={vi.fn()}
                           resolvedDark={false} waitingForReview={waitingForReview}
                           onOpenReview={onOpenReview} />);
        return onOpenReview;
    };

    it.each([[1, "1 page waiting for review"], [2, "2 pages waiting for review"]])(
        "offers %i as a chip that opens the view", (count, label) => {
            const open = show(count);
            fireEvent.click(screen.getByRole("button", { name: label }));
            expect(open).toHaveBeenCalledTimes(1);
            cleanup();
        });

    it("shows nothing when none wait", () => {
        show(0);
        expect(screen.queryByText(/waiting for review/)).toBeNull();
        cleanup();
    });
});

describe("ChatWindow: draft pages", () => {
    const show = (draftPages: number) => render(
        <ChatWindow sessionId="s1" mode="POWER_USER" hints={[]} onHints={vi.fn()} wikiName="w"
                    injectedQuery={null} onInjected={vi.fn()} onQuerySent={vi.fn()} showTip={false}
                    resolvedDark={false} draftPages={draftPages} />);

    it.each([[1, "1 draft page: run lint and report"], [4, "4 draft pages: run lint and report"]])(
        "offers %i as a chip that fills in the command", (count, label) => {
            show(count);
            fireEvent.click(screen.getByRole("button", { name: label }));
            expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("Run lint and report");
            expect(send).not.toHaveBeenCalled();
        });

    it("shows nothing without drafts", () => {
        show(0);
        expect(screen.queryByText(/draft page/)).toBeNull();
    });
});

describe("ChatWindow: a question from the graph page", () => {
    // It can arrive while an answer is streaming, now that the chat stays mounted on other tabs.
    it("waits for the answer in progress instead of being dropped", () => {
        const onInjected = vi.fn();
        const chat = () => <ChatWindow sessionId="s1" mode="POWER_USER" hints={[]} onHints={vi.fn()} wikiName="w"
                                       injectedQuery="What is EDVAC?" onInjected={onInjected}
                                       onQuerySent={vi.fn()} showTip={false} initialMessages={[]}
                                       resolvedDark={false} />;
        streaming = true;
        const view = render(chat());
        expect(send).not.toHaveBeenCalled();
        expect(onInjected).not.toHaveBeenCalled();
        expect(screen.getByText("Next: What is EDVAC?")).toBeDefined();
        streaming = false;
        view.rerender(chat());
        expect(send).toHaveBeenCalledWith("What is EDVAC?", expect.anything(), expect.anything());
        expect(onInjected).toHaveBeenCalledTimes(1);
    });
});

describe("ChatWindow: returning from another tab", () => {
    const chat = (visible: boolean) => <ChatWindow sessionId="s1" mode="POWER_USER" hints={[]} onHints={vi.fn()}
                                        wikiName="w" injectedQuery={null} onInjected={vi.fn()} onQuerySent={vi.fn()}
                                        showTip={false} initialMessages={[]} resolvedDark={false} visible={visible} />;
    /** A scroller with a height, which happy-dom does not work out. */
    function mounted() {
        const view = render(chat(true));
        const box = view.container.querySelector(".messages") as HTMLDivElement;
        Object.defineProperty(box, "scrollHeight", { value: 900, configurable: true });
        return { view, box };
    }

    it("shows the end of an answer that arrived meanwhile", () => {
        const { view, box } = mounted();
        view.rerender(chat(false));
        messages = [{ role: "assistant", content: "Arrived while away." }];
        view.rerender(chat(false));
        box.scrollTop = 0;                        // a hidden element keeps no new position
        view.rerender(chat(true));
        expect(box.scrollTop).toBe(900);
    });

    it("leaves the reading position when nothing arrived", () => {
        const { view, box } = mounted();
        box.scrollTop = 100;
        view.rerender(chat(false));
        view.rerender(chat(true));
        expect(box.scrollTop).toBe(100);
    });
});

describe("ChatWindow: following a job a reply started", () => {
    const props = { sessionId: "s1", mode: "POWER_USER", hints: [], onHints: vi.fn(), wikiName: "w",
        injectedQuery: null, onInjected: vi.fn(), onQuerySent: vi.fn(), showTip: false, resolvedDark: false };

    it("offers a Check job chip under the reply, which asks for the job's status", () => {
        messages = [{ id: "m1", role: "assistant", text: "Ingest job started.", job: { id: "j1", kind: "ingest" } }];
        render(<ChatWindow {...props} initialMessages={[]} />);
        fireEvent.click(screen.getByText("Check job j1"));
        expect(send).toHaveBeenCalledWith("What is the status of job j1?",
                                          expect.anything(), expect.anything());
    });

    it("follows a job the stream reports", () => {
        render(<ChatWindow {...props} initialMessages={[]} />);
        onJobStartedArg?.({ id: "j9", kind: "lint" });
        expect(track).toHaveBeenCalledWith({ id: "j9", kind: "lint" });
    });

    it("follows unfinished jobs from earlier replies after a reload", () => {
        const earlier = [{ id: "m0", role: "assistant" as const,
            text: "Ingest job started for `x`.\n\n**Job ID:** `abc123`\n\nUse it." }];
        render(<ChatWindow {...props} initialMessages={earlier} />);
        expect(track).toHaveBeenCalledWith({ id: "abc123", kind: "ingest" });
    });

    it("follows nothing on a reload when no earlier reply started a job", () => {
        render(<ChatWindow {...props} initialMessages={[{ id: "m0", role: "assistant", text: "Hello" }]} />);
        expect(track).not.toHaveBeenCalled();
    });
});

describe("ChatWindow: a run the caller cannot continue", () => {
    const props = { sessionId: "s1", mode: "POWER_USER", hints: ["a hint"], onHints: vi.fn(), wikiName: "w",
        injectedQuery: null, onInjected: vi.fn(), onQuerySent: vi.fn(), showTip: false, resolvedDark: false,
        initialMessages: [] };

    it("replaces the question box with a note and a way to start a new run", () => {
        const onNewRun = vi.fn();
        render(<ChatWindow {...props} readOnly onNewRun={onNewRun} />);
        expect(screen.queryByPlaceholderText("Ask your wiki...")).toBeNull();
        expect(screen.queryByText("a hint")).toBeNull();
        expect(screen.getByText(/another user/i)).toBeTruthy();
        fireEvent.click(screen.getByRole("button", { name: /new run/i }));
        expect(onNewRun).toHaveBeenCalled();
    });

    it("keeps the question box for a run the caller owns", () => {
        render(<ChatWindow {...props} />);
        expect(screen.getByPlaceholderText("Ask your wiki...")).toBeTruthy();
    });

    it("tells the app when an answer is running", () => {
        const onBusyChange = vi.fn();
        streaming = true;
        render(<ChatWindow {...props} onBusyChange={onBusyChange} />);
        expect(onBusyChange).toHaveBeenLastCalledWith(true);
    });
});
