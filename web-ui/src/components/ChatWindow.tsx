// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 William Johnason / axoviq.com

import { Fragment, useRef, useEffect, useLayoutEffect, useState, useCallback } from "react";
import { MessageBubble } from "./MessageBubble";
import { HintChips } from "./HintChips";
import { Hero } from "./Hero";
import { LINT_COMMAND } from "../maintenancePrompt";
import { useQueryStream } from "../useQueryStream";
import type { Message } from "../useQueryStream";
import type { JobRef } from "../api";
import { useJobFollowUp } from "../useJobFollowUp";
import { jobsInText } from "../jobFollowUp";
import { SettingsPopover, readTimeoutSetting, readMaxResultsSetting } from "./SettingsPopover";
import ToolProgressBlock from "./ToolProgressBlock";
import ConfirmCard from "./ConfirmCard";
import ScopedConfirmCard from "./ScopedConfirmCard";
import { CrossWikiToggle } from "./CrossWikiToggle";
import { CrossWikiBar } from "./CrossWikiBar";

const _OPERATION_RE = /\b(run|lint|ingest|resolve|orphan|promote|discard|backup|fix|schedule|archive)\b/i;

interface Props {
    sessionId: string | null;
    mode: string;
    hints: string[];
    onHints: (hints: string[] | undefined, prePrompt?: string) => void;
    wikiName: string;
    injectedQuery: string | null;
    onInjected: () => void;
    onQuerySent: () => void;
    /** A question the user typed, as opposed to a suggestion chip or a graph question. */
    onOwnQuestion?: () => void;
    showTip: boolean;
    initialMessages?: Message[];
    pendingPrompt?: string | null;
    onPendingPromptConsumed?: () => void;
    onConfirmDecision?: (sessionId: string, runId: string, confirmed: boolean) => void;
    onScopedEditConfirmDecision?: (decision: {
        sessionId: string;
        runId: string;
        confirmed: boolean;
        mode: "blocks" | "page";
        includedBlockIds: string[];
        pageBody: string | null;
    }) => void;
    resolvedDark: boolean;
    waitingForReview?: number;          // staged pages; 0 for those who may not see them
    onOpenReview?: () => void;
    visible?: boolean;                  // false while another tab is shown
    draftPages?: number;                // waiting for lint; 0 for those who may not run it
    mayReview?: boolean;                // may open the Review tab (staged pages)
    onIngestFinished?: () => void;      // an ingest job ended: staged pages may have appeared
    readOnly?: boolean;                 // another user's run: read it, cannot continue it
    onNewRun?: () => void;
    onBusyChange?: (busy: boolean) => void;   // an answer is running
}

/** How many of the latest replies are looked at again, after a reload, for jobs left running. */
const RECENT_REPLIES = 5;

export function ChatWindow({
    sessionId, mode, hints, onHints, wikiName,
    injectedQuery, onInjected, onQuerySent, onOwnQuestion, showTip,
    initialMessages = [],
    pendingPrompt, onPendingPromptConsumed, onConfirmDecision,
    onScopedEditConfirmDecision,
    resolvedDark,
    waitingForReview = 0, onOpenReview, visible = true, draftPages = 0,
    mayReview = false, onIngestFinished, readOnly = false, onNewRun, onBusyChange,
}: Props) {
    // Cross-wiki state — must be declared before useQueryStream so setters are available
    const [crossWikiEnabled, setCrossWikiEnabled] = useState(() => {
        try { return localStorage.getItem("crossWikiEnabled") === "true"; }
        catch { return false; }
    });
    const [crossWikiToast, setCrossWikiToast] = useState(false);
    const [crossWikiBarState, setCrossWikiBarState] = useState<"idle" | "searching" | "done">("idle");
    const [crossWikiWikis, setCrossWikiWikis] = useState<string[]>([]);
    const [crossWikiResponded, setCrossWikiResponded] = useState<string[]>([]);
    // Text a suggestion chip put in the input box, to tell it apart from a typed question.
    const chipText = useRef<string | null>(null);
    const [crossWikiOffline, setCrossWikiOffline] = useState<string[]>([]);
    const [crossWikiUnlinked, setCrossWikiUnlinked] = useState<string[]>([]);

    // useQueryStream is created first and needs to start following a job; the follower needs its
    // appendMessage. The ref ties the two.
    const trackJob = useRef<(job: JobRef) => void>(() => {});
    const { appendMessage, messages, streaming, error, send, progressLines, pendingConfirm, setPendingConfirm, pendingScopedConfirm, setPendingScopedConfirm } = useQueryStream(
        sessionId, onHints, initialMessages, onQuerySent,
        {
            onWikisQuerying: (wikis) => { setCrossWikiBarState("searching"); setCrossWikiWikis(wikis); },
            onWikisResult: (responded, offline, unlinked) => {
                setCrossWikiBarState("done");
                setCrossWikiResponded(responded);
                setCrossWikiOffline(offline);
                setCrossWikiUnlinked(unlinked);
            },
            onCrossWikiSkipped: () => { setCrossWikiBarState("idle"); },
        },
        (job) => trackJob.current(job),
    );
    const { track } = useJobFollowUp(appendMessage, () => onIngestFinished?.(), mayReview);
    useEffect(() => { trackJob.current = track; }, [track]);

    useEffect(() => { onBusyChange?.(streaming); }, [streaming, onBusyChange]);
    // Leaving the page or this chat ends the busy state with it.
    useEffect(() => () => onBusyChange?.(false), [onBusyChange]);

    // After a reload the replies come back as text: pick up jobs they started that never reported.
    useEffect(() => {
        for (const m of initialMessages.slice(-RECENT_REPLIES)) {
            if (m.role === "assistant") for (const job of jobsInText(m.text)) track(job);
        }
    }, []); // eslint-disable-line react-hooks/exhaustive-deps
    const [input, setInput] = useState("");
    const [noCache, setNoCache] = useState(false);
    const [timeoutSeconds, setTimeoutSeconds] = useState(readTimeoutSetting);
    const [maxResults, setMaxResults] = useState(readMaxResultsSetting);
    const [showSettings, setShowSettings] = useState(false);
    const messagesRef = useRef<HTMLDivElement>(null);
    const inputRef = useRef<HTMLTextAreaElement>(null);

    // Show a brief reminder toast when landing on Chat with cross-wiki already enabled.
    // Fires when a run starts: ChatWindow stays mounted while other tabs are shown.
    useEffect(() => {
        if (crossWikiEnabled) {
            setCrossWikiToast(true);
            const t = setTimeout(() => setCrossWikiToast(false), 5200);
            return () => clearTimeout(t);
        }
    }, []); // eslint-disable-line react-hooks/exhaustive-deps

    // Focus textarea when the session becomes ready (initial load, new run, session resume)
    useEffect(() => {
        if (sessionId) setTimeout(() => inputRef.current?.focus(), 0);
    }, [sessionId]);

    // Refocus textarea when streaming ends so the user can type the next query immediately
    const prevStreamingRef = useRef(false);
    useEffect(() => {
        if (prevStreamingRef.current && !streaming) {
            setTimeout(() => inputRef.current?.focus(), 0);
        }
        prevStreamingRef.current = streaming;
    }, [streaming]);

    useEffect(() => {
        // send() drops a question while an answer is streaming, so hold it until then.
        if (injectedQuery !== null && !streaming) {
            onInjected();
            send(injectedQuery, noCache, timeoutSeconds);
        }
    }, [injectedQuery, streaming, onInjected, send, noCache, timeoutSeconds]);

    useLayoutEffect(() => {
        const el = messagesRef.current;
        if (el) el.scrollTop = el.scrollHeight;
    }, [messages]);

    // A hidden element cannot be scrolled, so what arrives on another tab is caught up with on
    // return. With nothing new, the reading position stays.
    const unseen = useRef(false);
    const shown = useRef(visible);
    useLayoutEffect(() => {
        if (!shown.current) unseen.current = true;
    }, [messages, progressLines, pendingConfirm, pendingScopedConfirm]);
    useLayoutEffect(() => {
        shown.current = visible;
        const el = messagesRef.current;
        if (visible && unseen.current && el) el.scrollTop = el.scrollHeight;
        if (visible) unseen.current = false;
    }, [visible]);

    // Scroll to bottom when either confirm card appears so it's always visible
    useLayoutEffect(() => {
        const el = messagesRef.current;
        if (el && pendingConfirm) el.scrollTop = el.scrollHeight;
    }, [pendingConfirm]);
    useLayoutEffect(() => {
        const el = messagesRef.current;
        if (el && pendingScopedConfirm) el.scrollTop = el.scrollHeight;
    }, [pendingScopedConfirm]);

    // Scroll to bottom as workflow tool_progress lines arrive
    useLayoutEffect(() => {
        const el = messagesRef.current;
        if (el) el.scrollTop = el.scrollHeight;
    }, [progressLines]);

    useEffect(() => {
        if (pendingPrompt != null) {
            setInput(pendingPrompt);
            setTimeout(() => inputRef.current?.focus(), 0);
        }
    }, [pendingPrompt]);

    /** A suggestion goes into the box for the user to send. */
    const pickHint = (hint: string) => {
        chipText.current = hint;
        setInput(hint);
        setTimeout(() => inputRef.current?.focus(), 0);
    };

    const submit = () => {
        const q = input.trim();
        if (!q) return;
        setInput("");
        onPendingPromptConsumed?.();
        // A suggestion sent as-is is not a question of the user's own.
        if (q !== chipText.current) onOwnQuestion?.();
        chipText.current = null;
        if (crossWikiEnabled) {
            setCrossWikiBarState("idle");
            setCrossWikiWikis([]);
            setCrossWikiResponded([]);
            setCrossWikiOffline([]);
            setCrossWikiUnlinked([]);
        }
        send(q, noCache, timeoutSeconds, crossWikiEnabled);
    };

    const handleChipClick = useCallback((value: string) => {
        onPendingPromptConsumed?.();
        send(value, noCache, timeoutSeconds, crossWikiEnabled);
    }, [send, noCache, timeoutSeconds, onPendingPromptConsumed, crossWikiEnabled]);

    const handleKey = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
        if (e.key === "Enter" && !e.shiftKey && !e.ctrlKey) {
            e.preventDefault();
            submit();
        } else if (e.key === "Enter" && e.ctrlKey) {
            e.preventDefault();
            const ta = e.currentTarget;
            const start = ta.selectionStart;
            const end = ta.selectionEnd;
            const next = input.slice(0, start) + "\n" + input.slice(end);
            setInput(next);
            requestAnimationFrame(() => { ta.selectionStart = ta.selectionEnd = start + 1; });
        }
    };

    return (
        <div className="chat-window">
            <CrossWikiBar
                state={crossWikiBarState}
                wikis={crossWikiWikis}
                responded={crossWikiResponded}
                offline={crossWikiOffline}
                unlinked={crossWikiUnlinked}
            />
            <div className="messages" ref={messagesRef} aria-live="polite">
                {messages.length === 0
                    ? <Hero mode={mode} resolvedDark={resolvedDark} />
                    : (
                        <div className="messages-list">
                            {messages
                                // While streaming, hide the trailing empty assistant bubble —
                                // the sticky footer indicator already shows the waiting state.
                                .filter((m, i) => !(
                                    streaming &&
                                    i === messages.length - 1 &&
                                    m.role === "assistant" &&
                                    !m.text
                                ))
                                .map((m) => (
                                    <Fragment key={m.id}>
                                        <MessageBubble
                                            msg={m}
                                            wikiName={wikiName}
                                            maxResults={maxResults}
                                            onChipClick={handleChipClick}
                                        />
                                        {m.job && (
                                            <div className="hint-chips">
                                                <button className="hint-chip"
                                                        onClick={() => send(`What is the status of job ${m.job!.id}?`, noCache, timeoutSeconds)}>
                                                    Check job {m.job.id}
                                                </button>
                                            </div>
                                        )}
                                    </Fragment>
                                ))
                            }
                        </div>
                    )
                }
                {progressLines.length > 0 && (
                    <ToolProgressBlock lines={progressLines} collapsed={!streaming} />
                )}
                {pendingConfirm && (
                    <ConfirmCard
                        message={pendingConfirm.message}
                        yesLabel={pendingConfirm.yes_label}
                        noLabel={pendingConfirm.no_label}
                        diff={pendingConfirm.diff}
                        timeoutSeconds={pendingConfirm.timeout_seconds}
                        onConfirm={() => {
                            setPendingConfirm(null);
                            onConfirmDecision?.(pendingConfirm.session_id, pendingConfirm.run_id, true);
                        }}
                        onDecline={() => {
                            setPendingConfirm(null);
                            onConfirmDecision?.(pendingConfirm.session_id, pendingConfirm.run_id, false);
                        }}
                    />
                )}
                {pendingScopedConfirm && (
                    <ScopedConfirmCard
                        sessionId={pendingScopedConfirm.session_id}
                        pageSlug={pendingScopedConfirm.page_slug}
                        currentBody={pendingScopedConfirm.current_body}
                        accumulatedBody={pendingScopedConfirm.accumulated_body}
                        blocks={pendingScopedConfirm.blocks}
                        defaultTab={pendingScopedConfirm.default_tab}
                        headerMessage={pendingScopedConfirm.header_message}
                        rationale={pendingScopedConfirm.rationale}
                        timeoutSeconds={pendingScopedConfirm.timeout_seconds}
                        onDecide={(result) => {
                            const captured = pendingScopedConfirm;
                            setPendingScopedConfirm(null);
                            onScopedEditConfirmDecision?.({
                                sessionId: captured.session_id,
                                runId: captured.run_id,
                                confirmed: result.confirmed,
                                mode: result.mode,
                                includedBlockIds: result.includedBlockIds,
                                pageBody: result.pageBody,
                            });
                        }}
                    />
                )}
                {error && <p className="error-banner" role="alert">{error}</p>}
            </div>
            {streaming && injectedQuery !== null && <p className="queued-question">Next: {injectedQuery}</p>}
            {streaming && (
                <div className="streaming-footer-indicator" aria-live="polite" aria-label="Synthadoc is working">
                    <div className="bubble-thinking">
                        <span /><span /><span />
                    </div>
                </div>
            )}
            {readOnly ? (
                <div className="input-dock">
                    <p className="session-resume-tip">
                        This run belongs to another user. You can read it, but only its owner can continue it.
                    </p>
                    <button className="hint-chip" onClick={onNewRun}>Start a new run</button>
                </div>
            ) : (
            <div className="input-dock">
                {(waitingForReview > 0 || draftPages > 0) && (
                    <div className="hint-chips">
                        {waitingForReview > 0 && (
                            <button className="hint-chip review-chip" onClick={onOpenReview}>
                                {waitingForReview === 1
                                    ? "1 page waiting for review" : `${waitingForReview} pages waiting for review`}
                            </button>
                        )}
                        {draftPages > 0 && (
                            <button className="hint-chip review-chip" onClick={() => pickHint(LINT_COMMAND)}>
                                {draftPages === 1 ? "1 draft page" : `${draftPages} draft pages`}: run lint and report
                            </button>
                        )}
                    </div>
                )}
                <HintChips hints={hints} onSelect={pickHint} />
                <div className="input-options">
                    <label className="bypass-cache-label">
                        <input
                            type="checkbox"
                            checked={noCache}
                            onChange={(e) => setNoCache(e.target.checked)}
                            disabled={streaming}
                        />
                        Bypass cache
                    </label>
                    <div className="settings-anchor">
                        <button
                            className="settings-gear-btn"
                            aria-label="Settings"
                            aria-expanded={showSettings}
                            onClick={() => setShowSettings((s) => !s)}
                        >
                            ⚙
                        </button>
                        {showSettings && (
                            <SettingsPopover
                                timeoutSeconds={timeoutSeconds}
                                onChangeTimeout={setTimeoutSeconds}
                                maxResults={maxResults}
                                onChangeMaxResults={setMaxResults}
                                onClose={() => setShowSettings(false)}
                            />
                        )}
                    </div>
                </div>
                {crossWikiToast && (
                    <div className="cross-wiki-landing-toast">
                        🌐 Cross-wiki search is ON — your queries will search across all wikis
                    </div>
                )}
                <div className="input-row">
                    <textarea
                        ref={inputRef}
                        className="query-input"
                        aria-label="Ask your wiki"
                        value={input}
                        onChange={(e) => {
                            setInput(e.target.value);
                            if (e.target.value === "" && onPendingPromptConsumed) {
                                onPendingPromptConsumed();
                            }
                        }}
                        onKeyDown={handleKey}
                        placeholder="Ask your wiki..."
                        disabled={streaming || !sessionId}
                        rows={2}
                    />
                    <CrossWikiToggle
                        enabled={crossWikiEnabled}
                        onChange={(val) => {
                            setCrossWikiEnabled(val);
                            try { localStorage.setItem("crossWikiEnabled", String(val)); } catch { /* ignore */ }
                            if (!val) setCrossWikiBarState("idle");
                        }}
                    />
                    <button
                        className="send-btn"
                        aria-label={streaming ? "Sending" : "Ask"}
                        onClick={submit}
                        disabled={streaming || !sessionId || !input.trim()}
                    >
                        {streaming ? "…" : "Ask"}
                    </button>
                </div>
                {crossWikiEnabled && _OPERATION_RE.test(input) && (
                    <p className="cross-wiki-operation-hint">
                        Note: Operation commands work on the current wiki only.
                    </p>
                )}
                <p className="input-keyboard-hint">
                    Enter or click "Ask" to send · Shift+Enter or Ctrl+Enter for new line
                </p>
                {initialMessages.length > 0 && messages.length === initialMessages.length && (
                    <p className="session-resume-tip">
                        Session restored — type a follow-up to continue this conversation.
                    </p>
                )}
                {showTip && messages.length === 0 && (
                    <p className="input-tip">
                        Tip: Select a recent run from the sidebar to load it into the prompt.
                    </p>
                )}
            </div>
            )}
        </div>
    );
}
