// @vitest-environment happy-dom
// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Peter White / axoviq.com
import { describe, it, expect, afterEach, beforeEach, vi } from "vitest";
import { renderHook, act, cleanup } from "@testing-library/react";
import { useTheme } from "./useTheme";

/** A matchMedia stand-in the test can flip, like an OS switching between dark and light. */
function fakeOs(initialDark: boolean) {
    const listeners = new Set<(e: { matches: boolean }) => void>();
    let dark = initialDark;
    vi.stubGlobal("matchMedia", (query: string) => ({
        get matches() { return query.includes("dark") ? dark : !dark; },
        addEventListener: (_: string, fn: (e: { matches: boolean }) => void) => listeners.add(fn),
        removeEventListener: (_: string, fn: (e: { matches: boolean }) => void) => listeners.delete(fn),
    }));
    return {
        set(next: boolean) { dark = next; listeners.forEach((fn) => fn({ matches: next })); },
        count: () => listeners.size,
    };
}

beforeEach(() => localStorage.clear());
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe("useTheme resolvedDark", () => {
    it("system mode follows a change of the OS while the app is open", () => {
        const os = fakeOs(false);
        const { result } = renderHook(() => useTheme());
        expect(result.current.mode).toBe("system");
        expect(result.current.resolvedDark).toBe(false);
        act(() => os.set(true));
        expect(result.current.resolvedDark).toBe(true);
        act(() => os.set(false));
        expect(result.current.resolvedDark).toBe(false);
    });

    it("an explicit dark mode ignores the OS", () => {
        localStorage.setItem("synthadoc-theme", "dark");
        const os = fakeOs(false);
        const { result } = renderHook(() => useTheme());
        expect(result.current.resolvedDark).toBe(true);
        act(() => os.set(false));
        expect(result.current.resolvedDark).toBe(true);
    });

    it("an explicit light mode stays light when the OS is dark", () => {
        localStorage.setItem("synthadoc-theme", "light");
        fakeOs(true);
        const { result } = renderHook(() => useTheme());
        expect(result.current.resolvedDark).toBe(false);
    });

    it("removes its listener when the component goes away", () => {
        const os = fakeOs(false);
        const { unmount } = renderHook(() => useTheme());
        expect(os.count()).toBe(1);
        unmount();
        expect(os.count()).toBe(0);
    });
});
