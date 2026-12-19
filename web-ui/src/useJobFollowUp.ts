// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Paul Chen / axoviq.com

import { useCallback, useEffect, useRef } from "react";
import { apiFetch } from "./auth/apiFetch";
import type { JobRef } from "./api";
import { JOB } from "./jobStatus";
import { describeJobOutcome, type JobResultLike } from "./jobFollowUp";

const FIRST_DELAY_MS = 2000;
const MAX_DELAY_MS = 10000;
const GIVE_UP_AFTER_MS = 10 * 60 * 1000;
const REPORTED_KEY = "synthadoc.reportedJobs";
const REPORTED_MAX = 200;

const TERMINAL = new Set<string>([JOB.COMPLETED, JOB.SKIPPED, JOB.FAILED, JOB.DEAD, JOB.CANCELLED]);

function readReported(): string[] {
    try { return JSON.parse(localStorage.getItem(REPORTED_KEY) ?? "[]") as string[]; }
    catch { return []; }
}
function markReported(id: string): void {
    try { localStorage.setItem(REPORTED_KEY, JSON.stringify([...readReported(), id].slice(-REPORTED_MAX))); }
    catch { /* storage unavailable: worst case a job is reported again after a reload */ }
}

/** Follows jobs chat started: polls each until it ends, then posts the outcome once. */
export function useJobFollowUp(
    appendMessage: (text: string) => void,
    onIngestFinished: () => void,
    mayReview = true,
) {
    const timers = useRef(new Map<string, ReturnType<typeof setTimeout>>());
    const appendRef = useRef(appendMessage);
    const finishedRef = useRef(onIngestFinished);
    const reviewRef = useRef(mayReview);
    useEffect(() => {
        appendRef.current = appendMessage;
        finishedRef.current = onIngestFinished;
        reviewRef.current = mayReview;
    });

    const track = useCallback((job: JobRef) => {
        if (timers.current.has(job.id) || readReported().includes(job.id)) return;
        let waited = 0;
        const stop = () => { timers.current.delete(job.id); };
        const poll = async (delay: number) => {
            waited += delay;
            try {
                const r = await apiFetch(`/jobs/${job.id}`, { cache: "no-store" });
                if (r.status === 403 || r.status === 404) { stop(); return; }   // not ours to see
                if (r.ok) {
                    const body = await r.json() as { status: string; result?: JobResultLike; error?: string };
                    if (TERMINAL.has(body.status)) {
                        stop();
                        markReported(job.id);
                        appendRef.current(describeJobOutcome(
                            job, body.status, body.result ?? null, body.error ?? null, reviewRef.current));
                        if (job.kind === "ingest") finishedRef.current();
                        return;
                    }
                }
            } catch { /* network hiccup: try again */ }
            if (waited >= GIVE_UP_AFTER_MS) {
                stop();
                appendRef.current(
                    `${job.kind[0].toUpperCase()}${job.kind.slice(1)} job \`${job.id}\` is still running. ` +
                    `Ask "What is the status of job ${job.id}?" to see how it is going.`);
                return;
            }
            const next = Math.min(Math.round(delay * 1.5), MAX_DELAY_MS);
            timers.current.set(job.id, setTimeout(() => { void poll(next); }, next));
        };
        timers.current.set(job.id, setTimeout(() => { void poll(FIRST_DELAY_MS); }, FIRST_DELAY_MS));
    }, []);

    useEffect(() => {
        const live = timers.current;
        return () => { live.forEach(clearTimeout); live.clear(); };
    }, []);

    return { track };
}
