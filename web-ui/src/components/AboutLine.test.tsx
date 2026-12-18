// @vitest-environment happy-dom
// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Peter White / axoviq.com
import { describe, it, expect, afterEach, vi } from "vitest";
import { render, screen, cleanup, waitFor } from "@testing-library/react";
import { renderHook } from "@testing-library/react";
import { AboutLine } from "./AboutLine";
import { Sidebar } from "./Sidebar";
import { useAbout } from "../useAbout";
import { copyrightYears, FIRST_RELEASE_YEAR } from "../copyright";

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const json = (body: unknown, ok = true) => () => Promise.resolve({ ok, status: ok ? 200 : 500, json: () => Promise.resolve(body) });

describe("AboutLine", () => {
    it("shows the product, version, copyright years and licence", () => {
        render(<AboutLine version="1.6.0" />);
        const years = copyrightYears(FIRST_RELEASE_YEAR, __BUILD_YEAR__);
        expect(screen.getByText(/Synthadoc 1\.6\.0/)).toBeTruthy();
        expect(screen.getByText(new RegExp(`© ${years} axoviq\\.com`))).toBeTruthy();
    });

    it("shows Synthadoc with no number when the version is not known", () => {
        const { container } = render(<AboutLine version={null} />);
        expect(container.textContent).toMatch(/^Synthadoc ·/);
        expect(container.textContent).not.toMatch(/\d+\.\d+\.\d+/);
    });

    it("opens the licence and the source in a new tab without leaking the opener", () => {
        render(<AboutLine version="1.6.0" />);
        const licence = screen.getByRole("link", { name: /AGPL-3\.0 licence/ });
        const source = screen.getByRole("link", { name: "Source" });
        expect(licence.getAttribute("href")).toBe("https://github.com/axoviq-ai/synthadoc/blob/main/LICENSE");
        expect(source.getAttribute("href")).toBe("https://github.com/axoviq-ai/synthadoc");
        for (const link of [licence, source]) {
            expect(link.getAttribute("target")).toBe("_blank");
            expect(link.getAttribute("rel")).toBe("noopener noreferrer");
        }
    });

    it("can leave out the source link where another link already carries it", () => {
        render(<AboutLine version="1.6.0" showSource={false} />);
        expect(screen.queryByRole("link", { name: "Source" })).toBeNull();
    });
});

describe("useAbout", () => {
    it("reads the version from /status", async () => {
        vi.stubGlobal("fetch", vi.fn(json({ product: "Synthadoc", version: "1.6.0", pages: 3 })));
        const { result } = renderHook(() => useAbout());
        await waitFor(() => expect(result.current.version).toBe("1.6.0"));
    });

    it("stays without a version when the request fails", async () => {
        vi.stubGlobal("fetch", vi.fn(() => Promise.reject(new Error("network"))));
        const { result } = renderHook(() => useAbout());
        await new Promise((r) => setTimeout(r, 20));
        expect(result.current.version).toBeNull();
    });

    it("stays without a version when the answer has none, or is an error", async () => {
        vi.stubGlobal("fetch", vi.fn(json({ pages: 3 })));
        const first = renderHook(() => useAbout());
        await new Promise((r) => setTimeout(r, 20));
        expect(first.result.current.version).toBeNull();
        vi.stubGlobal("fetch", vi.fn(json({ detail: "boom" }, false)));
        const second = renderHook(() => useAbout());
        await new Promise((r) => setTimeout(r, 20));
        expect(second.result.current.version).toBeNull();
    });
});

describe("Sidebar footer", () => {
    it("shows the version once /status has answered, and survives its failure", async () => {
        vi.stubGlobal("fetch", vi.fn(json({ product: "Synthadoc", version: "9.9.9" })));
        const props = { wikiName: "w", connected: true, sessions: [], activeSessionId: null,
                        onSelectSession: () => {}, onNewRun: () => {}, resolvedDark: true,
                        open: false, onClose: () => {} };
        render(<Sidebar {...props} />);
        await waitFor(() => expect(screen.getByText(/Synthadoc 9\.9\.9/)).toBeTruthy());
        cleanup();
        vi.stubGlobal("fetch", vi.fn(() => Promise.reject(new Error("down"))));
        const { container } = render(<Sidebar {...props} />);
        await new Promise((r) => setTimeout(r, 20));
        expect(container.querySelector(".about-line")?.textContent).toMatch(/^Synthadoc ·/);
    });
});
