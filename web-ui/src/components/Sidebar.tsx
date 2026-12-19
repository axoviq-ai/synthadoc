// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Paul Chen / axoviq.com
import { useState, useEffect } from "react";
import sidebarBg from "../assets/sidebar-bg.png";
import type { SessionSummary } from "../useSessions";
import { AboutLine } from "./AboutLine";
import { SynthadocLogo } from "./SynthadocLogo";
import { useAbout } from "../useAbout";

function formatRelativeTime(ts: string): string {
    const ms = new Date(ts.includes("T") ? ts : ts + "Z").getTime();
    const diffMs = Date.now() - ms;
    const mins = Math.floor(diffMs / 60_000);
    if (mins < 1) return "just now";
    if (mins < 60) return `${mins}m ago`;
    const hours = Math.floor(mins / 60);
    if (hours < 24) return `${hours}h ago`;
    const days = Math.floor(hours / 24);
    if (days === 1) return "Yesterday";
    return `${days}d ago`;
}

const BUSY_TITLE = "Wait for the current answer to finish first, or the answer will be lost";

interface Props {
    wikiName: string;
    connected: boolean;
    sessions: SessionSummary[];
    activeSessionId: string | null;
    onSelectSession: (sessionId: string, mode: string) => void;
    onNewRun: () => void;
    resolvedDark: boolean;
    open: boolean;                       // narrow windows: the sidebar is a drawer
    onClose: () => void;
    busy?: boolean;                      // an answer is running: leaving the chat would lose it
}

export function Sidebar({ wikiName, connected, sessions, activeSessionId, onSelectSession, onNewRun, resolvedDark, open, onClose, busy = false }: Props) {
    const [expandedIds, setExpandedIds] = useState<Set<string>>(new Set());
    const { version } = useAbout();

    // Auto-expand the active session
    useEffect(() => {
        if (activeSessionId) {
            setExpandedIds(prev => new Set([...prev, activeSessionId]));
        }
    }, [activeSessionId]);

    const toggleExpand = (sessionId: string, e: React.MouseEvent) => {
        e.stopPropagation();
        setExpandedIds(prev => {
            const next = new Set(prev);
            next.has(sessionId) ? next.delete(sessionId) : next.add(sessionId);
            return next;
        });
    };

    return (
        <aside id="sidebar" className={`sidebar${open ? " sidebar-open" : ""}`} style={resolvedDark ? { backgroundImage: `url(${sidebarBg})` } : undefined}>
            <div className="sidebar-logo">
                <SynthadocLogo />
                <span className="sidebar-brand">Synthadoc</span>
            </div>

            <button className="new-run-btn" disabled={busy} title={busy ? BUSY_TITLE : undefined}
                    onClick={() => { onNewRun(); onClose(); }}>
                <span className="new-run-plus">+</span>
                New Run
            </button>

            <section className="sidebar-history">
                {sessions.length > 0 && (
                    <p className="sidebar-section-label">Recent Runs</p>
                )}
                <ul className="history-list">
                    {sessions.map((session) => {
                        const isActive = session.session_id === activeSessionId;
                        const isExpanded = expandedIds.has(session.session_id);
                        const hasChildren = session.questions.length > 1;

                        return (
                            <li key={session.session_id} className="session-group">
                                {/* Session root row */}
                                <div className={`history-item session-root${isActive ? " history-item-active" : ""}`}>
                                    {hasChildren && (
                                        <button
                                            type="button"
                                            className="session-expand-btn"
                                            onClick={(e) => toggleExpand(session.session_id, e)}
                                            aria-label={isExpanded ? "Collapse" : "Expand"}
                                            aria-expanded={isExpanded}
                                        >
                                            {isExpanded ? "▾" : "▸"}
                                        </button>
                                    )}
                                    {/* A button, so the keyboard reaches it; it stretches over the whole row. */}
                                    <button
                                        type="button"
                                        className="session-select"
                                        disabled={busy}
                                        onClick={() => { onSelectSession(session.session_id, session.mode); onClose(); }}
                                        title={busy ? BUSY_TITLE : session.first_q}
                                    >
                                        {!hasChildren && <span className="history-icon"><RunIcon /></span>}
                                        <span className="history-details">
                                            <span className="history-question">{session.first_q}</span>
                                            <span className="history-time">
                                                {formatRelativeTime(session.last_active)}
                                                {session.mine === false && (
                                                    <span className="session-turn-badge">read only</span>
                                                )}
                                                {hasChildren && (
                                                    <span className="session-turn-badge">
                                                        {session.turn_count} turns
                                                    </span>
                                                )}
                                            </span>
                                        </span>
                                    </button>
                                </div>

                                {/* Child turns */}
                                {hasChildren && isExpanded && (
                                    <ul className="session-children">
                                        {session.questions.slice(1).map((turn, idx) => (
                                            <li
                                                key={idx}
                                                className={`session-child${isActive ? " session-child-active" : ""}`}
                                            >
                                                <button
                                                    type="button"
                                                    className="session-select"
                                                    disabled={busy}
                                                    onClick={() => { onSelectSession(session.session_id, session.mode); onClose(); }}
                                                    title={busy ? BUSY_TITLE : turn}
                                                >
                                                    <span className="session-child-icon">↳</span>
                                                    <span className="session-child-text">{turn}</span>
                                                </button>
                                            </li>
                                        ))}
                                    </ul>
                                )}
                            </li>
                        );
                    })}
                </ul>
            </section>

            <div className="sidebar-footer">
                <a
                    className="sidebar-github"
                    href="https://github.com/axoviq-ai/synthadoc"
                    target="_blank"
                    rel="noreferrer"
                >
                    <GithubIcon />
                    <span>Open Source</span>
                </a>
                <span className="sidebar-wiki-name">{wikiName || "—"}</span>
                <span
                    className={`sidebar-dot ${connected ? "sidebar-dot-ok" : "sidebar-dot-connecting"}`}
                    title={connected ? "Connected" : "Connecting…"}
                />
                {/* "Open Source" above is the source link; this line adds product, release and licence. */}
                <AboutLine version={version} showSource={false} />
            </div>
        </aside>
    );
}


function RunIcon() {
    return (
        <svg width="13" height="13" viewBox="0 0 14 14" fill="none" xmlns="http://www.w3.org/2000/svg">
            <rect x="1.5" y="1.5" width="11" height="11" rx="2.5" stroke="currentColor" strokeWidth="1.2"/>
            <path d="M4 5.5h6M4 8h4" stroke="currentColor" strokeWidth="1.2" strokeLinecap="round"/>
        </svg>
    );
}

function GithubIcon() {
    return (
        <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" xmlns="http://www.w3.org/2000/svg">
            <path d="M12 2C6.477 2 2 6.484 2 12.017c0 4.425 2.865 8.18 6.839 9.504.5.092.682-.217.682-.483 0-.237-.008-.868-.013-1.703-2.782.605-3.369-1.343-3.369-1.343-.454-1.158-1.11-1.466-1.11-1.466-.908-.62.069-.608.069-.608 1.003.07 1.531 1.032 1.531 1.032.892 1.53 2.341 1.088 2.91.832.092-.647.35-1.088.636-1.338-2.22-.253-4.555-1.113-4.555-4.951 0-1.093.39-1.988 1.029-2.688-.103-.253-.446-1.272.098-2.65 0 0 .84-.27 2.75 1.026A9.564 9.564 0 0112 6.844c.85.004 1.705.115 2.504.337 1.909-1.296 2.747-1.027 2.747-1.027.546 1.379.202 2.398.1 2.651.64.7 1.028 1.595 1.028 2.688 0 3.848-2.339 4.695-4.566 4.943.359.309.678.92.678 1.855 0 1.338-.012 2.419-.012 2.747 0 .268.18.58.688.482A10.019 10.019 0 0022 12.017C22 6.484 17.522 2 12 2z"/>
        </svg>
    );
}
