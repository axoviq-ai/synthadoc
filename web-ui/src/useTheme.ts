// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Paul Chen / axoviq.com

import { useState, useEffect } from "react";

export type ThemeMode = "system" | "dark" | "light";

const STORAGE_KEY = "synthadoc-theme";

export function useTheme() {
    const [mode, setMode] = useState<ThemeMode>(() => {
        try {
            const s = localStorage.getItem(STORAGE_KEY);
            if (s === "dark" || s === "system" || s === "light") return s as ThemeMode;
        } catch { /* ignore */ }
        return "system";
    });

    useEffect(() => {
        const root = document.documentElement;
        if (mode === "system") {
            root.removeAttribute("data-theme");
        } else {
            root.setAttribute("data-theme", mode);
        }
        try { localStorage.setItem(STORAGE_KEY, mode); } catch { /* ignore */ }
    }, [mode]);

    // What the OS prefers, kept current: "System" must follow a change made while the app is open.
    const [osDark, setOsDark] = useState(() => window.matchMedia("(prefers-color-scheme: dark)").matches);
    useEffect(() => {
        const query = window.matchMedia("(prefers-color-scheme: dark)");
        const onChange = (e: { matches: boolean }) => setOsDark(e.matches);
        query.addEventListener("change", onChange);
        return () => query.removeEventListener("change", onChange);
    }, []);
    const resolvedDark = mode === "dark" || (mode === "system" && osDark);

    const cycle = () =>
        setMode(m => m === "system" ? "dark" : m === "dark" ? "light" : "system");

    return { mode, cycle, resolvedDark };
}
