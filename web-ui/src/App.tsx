// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Paul Chen / axoviq.com

import { useState, useCallback, useEffect, useRef } from "react";
import { useSession } from "./useSession";
import { useSessions } from "./useSessions";
import { getSessionMessages, getHints, getLifecycleStatus, getDraftCount } from "./api";
import { Sidebar } from "./components/Sidebar";
import { ChatWindow } from "./components/ChatWindow";
import { GraphView } from "./components/GraphView";
import { ThemeToggle } from "./components/ThemeToggle";
import { AccountBar } from "./auth/AccountBar";
import { useTheme } from "./useTheme";
import type { Message } from "./useQueryStream";
import heroBg from "./assets/hero-bg.png";
import { apiFetch } from "./auth/apiFetch";
import { useCan } from "./auth/authContext";
import { ReviewView } from "./review/ReviewView";
import { useCandidates } from "./review/useCandidates";
import { usePolled } from "./usePolled";
import { maintenancePrompt } from "./maintenancePrompt";

// How many chat responses to keep graph-sourced hint chips before replacing them,
// unless the user types a question of their own first.
const GRAPH_HINT_PIN_TURNS = 3;

export default function App() {
    const { mode: themeMode, cycle: cycleTheme, resolvedDark } = useTheme();
    // Below 768 px the sidebar is a drawer: opened from the menu button, closed by Escape, the
    // backdrop or a choice, and the cursor goes back to the button.
    const [drawerOpen, setDrawerOpen] = useState(false);
    const menuButton = useRef<HTMLButtonElement>(null);
    const refocusMenu = useRef(false);
    const closeDrawer = () => { refocusMenu.current = true; setDrawerOpen(false); };
    useEffect(() => {
        if (drawerOpen) {
            document.querySelector<HTMLElement>(".sidebar .new-run-btn")?.focus();
        } else if (refocusMenu.current) {
            refocusMenu.current = false;
            menuButton.current?.focus();
        }
    }, [drawerOpen]);
    useEffect(() => {
        if (!drawerOpen) return;
        const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") closeDrawer(); };
        const wide = window.matchMedia("(min-width: 768px)");
        const onWide = (e: { matches: boolean }) => { if (e.matches) setDrawerOpen(false); };
        document.addEventListener("keydown", onKey);
        wide.addEventListener("change", onWide);
        return () => { document.removeEventListener("keydown", onKey); wide.removeEventListener("change", onWide); };
    }, [drawerOpen]);
    const { session, hints, updateHints, sessionError, resetSession, resumeSession } = useSession();
    const { sessions, refresh: refreshSessions } = useSessions();
    const [resetKey, setResetKey] = useState(0);
    const [chatBusy, setChatBusy] = useState(false);          // an answer is running in the chat
    const [readOnlyRun, setReadOnlyRun] = useState(false);   // the open run is another user's
    const [activeSessionId, setActiveSessionId] = useState<string | null>(null);
    const [initialMessages, setInitialMessages] = useState<Message[]>([]);
    const [activeTab, setActiveTab] = useState<"chat" | "graph" | "review">("chat");
    const [injectedQuery, setInjectedQuery] = useState<string | null>(null);
    const [pendingPrompt, setPendingPrompt] = useState<string | null>(null);
    const [graphHints, setGraphHints] = useState<string[]>([]);
    const [hintLockLeft, setHintLockLeft] = useState(0);
    const mayMaintain = useCan("operate");
    const mayReview = useCan("write");
    const { candidates, refresh: refreshCandidates } = useCandidates(mayReview);
    // Only for those who can run lint, which is what publishes a draft.
    const { value: draftPages, refresh: refreshDrafts } = usePolled(mayMaintain, getDraftCount, 0);

    // Guard: only auto-fill the Ask field once per page load (not on every session reset).
    const initialPromptSetRef = useRef(false);

    // Displayed hints: graph-sourced (pinned) hints take priority while the lock is active
    const displayHints = hintLockLeft > 0 ? graphHints : hints;

    // Puts the most urgent maintenance step in the Ask box.
    const suggestMaintenance = useCallback(async () => {
        try {
            const [status, drafts] = await Promise.all([getLifecycleStatus(), getDraftCount()]);
            const prompt = maintenancePrompt(status, drafts);
            if (prompt) setPendingPrompt(prompt);
        } catch {
            // The suggestion is optional.
        }
    }, []);

    useEffect(() => {
        // Every one of these prompts is a maintenance step.
        if (!mayMaintain || !session?.session_id || initialPromptSetRef.current) return;
        initialPromptSetRef.current = true;
        void suggestMaintenance();
    }, [session?.session_id, mayMaintain, suggestMaintenance]);

    // Called from ChatWindow after each streamed response.
    // newHints === undefined means "leave the hint chips as they are" (a
    // cross-wiki operation was blocked and the backend has no next_hints of
    // its own — see useQueryStream).
    const handleChatHints = useCallback((newHints: string[] | undefined, prePrompt?: string) => {
        refreshCandidates();                        // the answer may have staged or removed a page
        refreshDrafts();                            // or written or published one
        if (newHints !== undefined) {
            setHintLockLeft(prev => {
                const next = Math.max(0, prev - 1);
                if (next === 0) updateHints(newHints);
                return next;
            });
        }
        if (prePrompt) {
            setPendingPrompt(prePrompt);
            setInjectedQuery(null);  // mutually exclusive
        }
    }, [updateHints, refreshCandidates, refreshDrafts]);

    // Keep the active highlight in sync with the current session (including the initial session on load)
    useEffect(() => {
        if (session?.session_id) setActiveSessionId(session.session_id);
    }, [session?.session_id]);

    const handleNewRun = useCallback(async () => {
        setResetKey((k) => k + 1);
        setInitialMessages([]);
        setActiveSessionId(null);
        setReadOnlyRun(false);
        setHintLockLeft(0);
        setActiveTab("chat");
        setPendingPrompt(null);
        await resetSession();
    }, [resetSession]);

    const handleSelectSession = useCallback(async (sessionId: string, mode: string) => {
        resumeSession(sessionId, mode);
        const [msgs, hintsResult] = await Promise.allSettled([
            getSessionMessages(sessionId),
            getHints(mode),
        ]);
        const mapped: Message[] = msgs.status === "fulfilled"
            ? msgs.value.map((m) => ({
                id: crypto.randomUUID(),
                role: m.role as "user" | "assistant",
                text: m.content,
                citations: m.citations.length > 0 ? m.citations : undefined,
                gapSuggestions: m.gap_suggestions.length > 0 ? m.gap_suggestions : undefined,
            }))
            : [];
        setInitialMessages(mapped);
        if (hintsResult.status === "fulfilled") updateHints(hintsResult.value);
        setHintLockLeft(0);
        setActiveSessionId(sessionId);
        setReadOnlyRun(sessions.find((x) => x.session_id === sessionId)?.mine === false);
        setActiveTab("chat");
        setPendingPrompt(null);
        setResetKey((k) => k + 1);
    }, [resumeSession, updateHints, sessions]);

    const handleQuerySent = useCallback(() => {
        refreshSessions();
    }, [refreshSessions]);

    const handleConfirmDecision = useCallback(async (sessionId: string, runId: string, confirmed: boolean) => {
        try {
            await apiFetch(`/action/confirm`, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ session_id: sessionId, run_id: runId, confirmed }),
            });
        } catch {
            // fire-and-forget; backend times out gracefully
        }
    }, []);

    const handleScopedConfirmDecision = useCallback(async (decision: {
        sessionId: string;
        runId: string;
        confirmed: boolean;
        mode: "blocks" | "page";
        includedBlockIds: string[];
        pageBody: string | null;
    }) => {
        try {
            await apiFetch(`/action/confirm-scoped`, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    session_id: decision.sessionId,
                    run_id: decision.runId,
                    confirmed: decision.confirmed,
                    mode: decision.mode,
                    included_block_ids: decision.includedBlockIds,
                    page_body: decision.pageBody,
                }),
            });
        } catch {
            // fire-and-forget; backend times out gracefully
        }
    }, []);

    return (
        <div className="app-layout">
            <Sidebar
                wikiName={session?.display_name || session?.wiki_name || ""}
                connected={!!session}
                sessions={sessions}
                activeSessionId={activeSessionId}
                busy={chatBusy}
                onSelectSession={handleSelectSession}
                onNewRun={handleNewRun}
                resolvedDark={resolvedDark}
                open={drawerOpen}
                onClose={() => { if (drawerOpen) closeDrawer(); }}
            />
            {drawerOpen && <div className="drawer-backdrop" onClick={closeDrawer} />}
            <main className="main-panel" inert={drawerOpen ? true : undefined}
                  style={resolvedDark ? { backgroundImage: `url(${heroBg})` } : undefined}>
                {sessionError && (
                    <p className="error-banner error-banner-top" role="alert">{sessionError}</p>
                )}
                <div className="tab-nav">
                    <button type="button" ref={menuButton} className="drawer-btn" aria-label="Navigation"
                            aria-expanded={drawerOpen} aria-controls="sidebar" onClick={() => setDrawerOpen(true)}>
                        <span aria-hidden="true">☰</span>
                    </button>
                    <button
                        className={`tab-btn${activeTab === "chat" ? " active" : ""}`}
                        onClick={() => setActiveTab("chat")}
                    >
                        Chat
                    </button>
                    <button
                        className={`tab-btn${activeTab === "graph" ? " active" : ""}`}
                        onClick={() => setActiveTab("graph")}
                    >
                        Graph
                    </button>
                    {mayReview && (
                        <button
                            className={`tab-btn${activeTab === "review" ? " active" : ""}`}
                            onClick={() => { refreshCandidates(); setActiveTab("review"); }}
                        >
                            {candidates.length ? `Review (${candidates.length})` : "Review"}
                        </button>
                    )}
                    <ThemeToggle mode={themeMode} onCycle={cycleTheme} />
                    <AccountBar />
                </div>
                {/* Hidden, not removed, on the other tabs: the conversation on screen, a half-typed
                    question and a streaming answer must survive a look at Review or Graph. */}
                <div style={{ display: activeTab === "chat" ? "contents" : "none" }}>
                    <ChatWindow
                        key={resetKey}
                        visible={activeTab === "chat"}
                        sessionId={session?.session_id ?? null}
                        mode={session?.mode ?? ""}
                        hints={displayHints}
                        onHints={handleChatHints}
                        wikiName={session?.wiki_name ?? ""}
                        injectedQuery={injectedQuery}
                        onInjected={() => setInjectedQuery(null)}
                        onQuerySent={handleQuerySent}
                        // A question of the user's own moves on from the graph page,
                        // so its pinned "Questions to explore" give way to fresh hints.
                        onOwnQuestion={() => setHintLockLeft(0)}
                        showTip={sessions.length > 0}
                        initialMessages={initialMessages}
                        pendingPrompt={pendingPrompt}
                        onPendingPromptConsumed={() => setPendingPrompt(null)}
                        onConfirmDecision={handleConfirmDecision}
                        onScopedEditConfirmDecision={handleScopedConfirmDecision}
                        resolvedDark={resolvedDark}
                        waitingForReview={candidates.length}
                        mayReview={mayReview}
                        readOnly={readOnlyRun}
                        onNewRun={handleNewRun}
                        onBusyChange={setChatBusy}
                        onIngestFinished={refreshCandidates}
                        draftPages={draftPages}
                        onOpenReview={() => { refreshCandidates(); setActiveTab("review"); }}
                    />
                </div>
                {activeTab === "review" && mayReview && (
                    <ReviewView candidates={candidates}
                                onChanged={() => { refreshCandidates(); refreshDrafts(); }}
                                // A promoted page is a draft until lint runs: say so now.
                                onPromoted={mayMaintain ? () => void suggestMaintenance() : undefined} />
                )}
                {activeTab === "graph" && (
                    <GraphView
                        onAskQuery={(q, nodeHints) => {
                            setInjectedQuery(q);
                            setPendingPrompt(null);
                            if (nodeHints?.length) {
                                setGraphHints(nodeHints);
                                setHintLockLeft(GRAPH_HINT_PIN_TURNS);
                            }
                            setActiveTab("chat");
                        }}
                    />
                )}
            </main>
        </div>
    );
}
