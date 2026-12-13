// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 William Johnason / axoviq.com
import { useCallback, useEffect, useRef, useState } from "react";

const POLL_MS = 20_000;
// Every read renews the sign-in session, so an unattended console must stop asking or the
// session would never time out for being idle.
const IDLE_MS = 5 * 60_000;
const INPUT = ["pointerdown", "pointermove", "keydown", "wheel", "touchstart"] as const;

/** Server state the UI is not told about: read now, on demand, and every so often while
 *  someone is at the screen. `read` must be a stable function. */
export function usePolled<T>(enabled: boolean, read: () => Promise<T>, empty: T): { value: T; refresh(): void } {
    const [value, setValue] = useState<T>(empty);
    const latest = useRef(0);                       // an older answer never replaces a newer one

    const refresh = useCallback(() => {
        if (!enabled) return;
        const turn = ++latest.current;
        read()
            .then((found) => { if (turn === latest.current) setValue(found); })
            .catch(() => { /* keep the last value; the next read may succeed */ });
    }, [enabled, read]);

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

    return { value: enabled ? value : empty, refresh };
}
