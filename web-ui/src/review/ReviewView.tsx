// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Peter White / axoviq.com
import { useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import { useCan } from "../auth/authContext";
import { markdownComponents } from "../markdownComponents";
import { markdownPlugins } from "../markdownPlugins";
import { decideCandidate, readCandidate, type Candidate, type CandidatePage, type Decision } from "./reviewApi";

const ASK_SOMEONE = "Only an operator or admin can promote or discard. Ask one of them.";
const HANDLED = "This page was already handled.";
const isWebAddress = (text: string) => /^https?:\/\//i.test(text);
const when = (created: string) => created.slice(0, 10);
const PER_PAGE = 50;

/** Staged pages: read one, then promote or discard it. */
export function ReviewView({ candidates, onChanged, onPromoted }:
                           { candidates: Candidate[]; onChanged(): void; onPromoted?(): void }) {
    const mayDecide = useCan("operate");
    const [page, setPage] = useState<CandidatePage | null>(null);
    const [confirming, setConfirming] = useState<Decision | null>(null);
    const [message, setMessage] = useState<string | null>(null);
    const [deciding, setDeciding] = useState(false);
    const [filter, setFilter] = useState("");
    const [at, setAt] = useState(0);                // which screenful of the list
    const busy = useRef(false);
    const wanted = useRef<string | null>(null);     // the page asked for last
    const latest = useRef(0);                       // only the last page asked for is shown
    const heading = useRef<HTMLHeadingElement>(null);

    // The page opens below the list: bring it into view, and tell a screen reader.
    useEffect(() => {
        if (!page) return;
        heading.current?.focus({ preventScroll: true });
        heading.current?.closest("article")?.scrollIntoView({ block: "start" });
    }, [page]);

    const notice = message && <p className="error-banner" role="alert">{message}</p>;

    const wantedText = filter.trim().toLowerCase();
    const matching = candidates.filter((c) =>
        c.title.toLowerCase().includes(wantedText) || c.slug.toLowerCase().includes(wantedText));
    const last = Math.max(0, Math.ceil(matching.length / PER_PAGE) - 1);
    const current = Math.min(at, last);             // the list shrinks as pages are decided on
    const first = current * PER_PAGE;
    const shown = matching.slice(first, first + PER_PAGE);
    const long = candidates.length > PER_PAGE;

    const gone = () => { setPage(null); setMessage(HANDLED); onChanged(); };

    const load = async (slug: string) => {
        const turn = ++latest.current;
        wanted.current = slug;
        setConfirming(null);
        // Nothing of another page stays pressable while this one is on its way.
        if (page && page.slug !== slug) setPage(null);
        try {
            const found = await readCandidate(slug);
            if (turn !== latest.current) return;
            if (found) setPage(found); else gone();
        } catch (error) {
            if (turn === latest.current) setMessage(error instanceof Error ? error.message : String(error));
        }
    };

    const decide = async (action: Decision) => {
        if (!page || busy.current) return;
        const { slug, title } = page;
        busy.current = true;
        setDeciding(true);
        setConfirming(null);
        setMessage(null);
        const result = await decideCandidate(slug, action, page.version);
        busy.current = false;
        setDeciding(false);
        if (result.ok && action === "promote") onPromoted?.();
        if (wanted.current !== slug) {
            // The reader has moved on: leave their page alone, and say which one this was about.
            if (!result.ok) setMessage(`${title}: ${result.gone ? HANDLED : result.message}`);
            if (result.ok || result.gone || result.changed) onChanged();
            return;
        }
        if (result.ok) { latest.current++; setPage(null); onChanged(); return; }
        if (result.gone) { gone(); return; }
        setMessage(result.message);
        if (result.changed) await load(slug);
    };

    const choose = (action: Decision) => {
        setMessage(null);
        if (!mayDecide) { setMessage(ASK_SOMEONE); return; }
        // These two lose text: a discarded page is deleted, a replaced one is overwritten.
        if (action === "discard" || page?.replaces_existing) setConfirming(action);
        else void decide(action);
    };

    return (
        <div className="review-view">
            {!page && notice}
            {candidates.length === 0 && !page && <p className="review-empty">No pages are waiting for review.</p>}
            {(long || filter) && (
                <div className="review-tools">
                    <input type="search" aria-label="Filter pages" placeholder="Filter by title or slug"
                           value={filter} onChange={(e) => { setFilter(e.target.value); setAt(0); }} />
                    {matching.length > PER_PAGE && (
                        <>
                            <span className="review-meta">
                                {first + 1}–{first + shown.length} of {matching.length}
                            </span>
                            <button type="button" disabled={current === 0}
                                    onClick={() => setAt(current - 1)}>Previous</button>
                            <button type="button" disabled={current === last}
                                    onClick={() => setAt(current + 1)}>Next</button>
                        </>
                    )}
                </div>
            )}
            {candidates.length > 0 && matching.length === 0 && <p className="review-empty">No page matches.</p>}
            <ul className="review-list">
                {shown.map((c) => (
                    <li key={c.slug}>
                        <button className={`review-item${page?.slug === c.slug ? " active" : ""}`}
                                onClick={() => { setMessage(null); void load(c.slug); }}>
                            <span className="review-title">{c.title}</span>
                            <span className="review-meta">{c.slug} · {c.confidence} · {when(c.created)}</span>
                            {c.replaces_existing && <span className="review-replaces">Replaces an existing page</span>}
                        </button>
                    </li>
                ))}
            </ul>
            {page && (
                <article className="review-page">
                    <h2 ref={heading} tabIndex={-1}>{page.title}</h2>
                    <p className="review-meta">Confidence: {page.confidence} · {when(page.created)}</p>
                    {page.sources.length > 0 && (
                        <ul className="review-sources">
                            {page.sources.map((source) => (
                                <li key={source}>
                                    {isWebAddress(source)
                                        ? <a href={source} target="_blank" rel="noopener noreferrer">{source}</a>
                                        : source}
                                </li>
                            ))}
                        </ul>
                    )}
                    <div className="review-actions">
                        {confirming ? (
                            <>
                                <span>{confirming === "discard"
                                    ? "Delete this page for good?" : "Overwrite the existing page?"}</span>
                                <button className="review-primary" disabled={deciding} onClick={() => void decide(confirming)}>Confirm</button>
                                <button onClick={() => setConfirming(null)}>Cancel</button>
                            </>
                        ) : (
                            <>
                                <button className="review-primary" disabled={deciding} onClick={() => choose("promote")}>Promote</button>
                                <button disabled={deciding} onClick={() => choose("discard")}>Discard</button>
                            </>
                        )}
                    </div>
                    {notice}
                    {/* Unreviewed text from outside: the app's safe renderer, no raw HTML. */}
                    <div className="bubble-md">
                        <ReactMarkdown remarkPlugins={markdownPlugins} components={markdownComponents}>
                            {page.body}
                        </ReactMarkdown>
                    </div>
                </article>
            )}
        </div>
    );
}
