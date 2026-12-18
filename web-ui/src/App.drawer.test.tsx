// @vitest-environment happy-dom
// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Peter White / axoviq.com
import { describe, it, expect, vi, afterEach, beforeEach } from "vitest";
import { render, screen, cleanup, fireEvent, act, waitFor } from "@testing-library/react";
import App from "./App";

type Listener = (e: { matches: boolean }) => void;
let listeners: Record<string, Set<Listener>> = {};

beforeEach(() => {
    listeners = {};
    vi.stubGlobal("matchMedia", (query: string) => ({
        matches: false,
        addEventListener: (_: string, fn: Listener) => { (listeners[query] ??= new Set()).add(fn); },
        removeEventListener: (_: string, fn: Listener) => { listeners[query]?.delete(fn); },
    }));
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
        const body = url === "/sessions" ? { session_id: "s", mode: "POWER_USER", initial_hints: [] }
            : url.startsWith("/sessions?") ? [] : {};
        return new Response(JSON.stringify(body));
    }));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const menuButton = () => screen.getByRole("button", { name: "Navigation" });
const panel = () => document.querySelector(".main-panel")!;
const sidebar = () => document.querySelector(".sidebar")!;
const show = async () => { render(<App />); await waitFor(() => expect(menuButton()).toBeDefined()); };

describe("the sidebar drawer on a narrow window", () => {
    it("opens from the menu button, moves the cursor into it and says it is expanded", async () => {
        await show();
        expect(menuButton().getAttribute("aria-expanded")).toBe("false");
        expect(menuButton().getAttribute("aria-controls")).toBe(sidebar().id);
        fireEvent.click(menuButton());
        expect(menuButton().getAttribute("aria-expanded")).toBe("true");
        expect(sidebar().classList.contains("sidebar-open")).toBe(true);
        await waitFor(() => expect(sidebar().contains(document.activeElement)).toBe(true));
    });

    it("keeps the main panel out of reach while it is open", async () => {
        await show();
        fireEvent.click(menuButton());
        expect(panel().hasAttribute("inert")).toBe(true);
        fireEvent.keyDown(document, { key: "Escape" });
        expect(panel().hasAttribute("inert")).toBe(false);
    });

    it("Escape closes it and puts the cursor back on the menu button", async () => {
        await show();
        fireEvent.click(menuButton());
        fireEvent.keyDown(document, { key: "Escape" });
        expect(sidebar().classList.contains("sidebar-open")).toBe(false);
        await waitFor(() => expect(document.activeElement).toBe(menuButton()));
    });

    it("a press on the backdrop closes it and returns the cursor", async () => {
        await show();
        expect(document.querySelector(".drawer-backdrop")).toBeNull();
        fireEvent.click(menuButton());
        fireEvent.click(document.querySelector(".drawer-backdrop")!);
        expect(sidebar().classList.contains("sidebar-open")).toBe(false);
        await waitFor(() => expect(document.activeElement).toBe(menuButton()));
    });

    it("closes by itself when the window becomes wide, so nothing stays inert", async () => {
        await show();
        fireEvent.click(menuButton());
        await act(async () => { listeners["(min-width: 768px)"]?.forEach((fn) => fn({ matches: true })); });
        expect(sidebar().classList.contains("sidebar-open")).toBe(false);
        expect(panel().hasAttribute("inert")).toBe(false);
    });
});
