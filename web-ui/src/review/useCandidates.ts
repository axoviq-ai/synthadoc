// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Peter White / axoviq.com
import { useCallback, useEffect, useRef, useState } from "react";
import { listCandidates, type Candidate } from "./reviewApi";

const POLL_MS = 20_000;
// Every read renews the sign-in session, so an unattended console must stop asking or the
// session would never time out for being idle.
const IDLE_MS = 5 * 60_000;
const INPUT = ["pointerdown", "pointermove", "keydown", "wheel", "touchstart"] as const;

/** The pages waiting for review. Polled, because an ingest started from chat finishes after
 *  its answer and the UI is not told. */
export function useCandidates(enabled: boolean): { candidates: Candidate[]; refresh(): void } {
    const [candidates, setCandidates] = useState<Candidate[]>([]);
    const latest = useRef(0);                       // an older answer never replaces a newer one

    const refresh = useCallback(() => {
        if (!enabled) return;
        const turn = ++latest.current;
        listCandidates()
            .then((found) => { if (turn === latest.current && Array.isArray(found)) setCandidates(found); })
            .catch(() => { /* keep the last list; the next read may succeed */ });
    }, [enabled]);

    useEffect(() => {
        if (!enabled) return;
        refresh();
        let lastInput = Date.now();
        const used = () => {
            const wasIdle = Date.now() - lastInput >= IDLE_MS;
            lastInput = Date.now();
            if (wasIdle) refresh();
        };
        INPUT.forEach((name) => window.addEventListener(name, used, { passive: true }));
        const timer = setInterval(() => {
            if (document.visibilityState === "visible" && Date.now() - lastInput < IDLE_MS) refresh();
        }, POLL_MS);
        return () => {
            clearInterval(timer);
            INPUT.forEach((name) => window.removeEventListener(name, used));
        };
    }, [enabled, refresh]);

    return { candidates: enabled ? candidates : [], refresh };
}
