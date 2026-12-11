// @vitest-environment happy-dom
// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 William Johnason / axoviq.com
//
// A wiki page, an ingested web page or an LLM answer can carry any text. None of it may run
// script in the web UI, and none of it may make the browser fetch something on its own:
// a remote image is a request made for whoever wrote the markdown (a tracking pixel, or page
// text carried out in the URL).
import { describe, it, expect, afterEach, vi } from "vitest";
import { render, cleanup, fireEvent } from "@testing-library/react";
import { MessageBubble } from "./components/MessageBubble";
import ConfirmCard from "./components/ConfirmCard";
import type { Message } from "./useQueryStream";

afterEach(cleanup);

const assistant = (text: string): Message => ({ id: "1", role: "assistant", text } as Message);
const bubble = (text: string) => render(<MessageBubble msg={assistant(text)} />).container;

describe("markup in the text stays inert", () => {
    it("drops <script>, <iframe>, <object> and event-handler tags", () => {
        const c = bubble(
            `before <script>window.__pwned = 1</script> <iframe src="https://evil.example"></iframe> ` +
            `<object data="x"></object> <img src=x onerror="window.__pwned = 1"> after`);
        expect(c.querySelector("script, iframe, object, embed, img")).toBeNull();
        expect(c.querySelector("[onerror], [onclick], [onload]")).toBeNull();
        expect((globalThis as Record<string, unknown>).__pwned).toBeUndefined();
    });

    it("drops raw <a href=javascript:> and <svg onload>", () => {
        const c = bubble(`<a href="javascript:alert(1)">x</a> <svg onload="alert(1)"></svg>`);
        expect(c.querySelector("a[href^='javascript' i], svg")).toBeNull();
    });

    it.each([
        "[click](javascript:alert(1))",
        "[click](JaVaScRiPt:alert(1))",
        "[click](data:text/html,<script>alert(1)</script>)",
        "[click](vbscript:msgbox(1))",
    ])("removes the address of a link to %s", (md) => {
        const c = bubble(md);
        for (const a of Array.from(c.querySelectorAll("a"))) {
            expect(a.getAttribute("href") ?? "").not.toMatch(/^\s*(javascript|data|vbscript):/i);
        }
    });

    it("renders the same in the confirm card", () => {
        const { container } = render(
            <ConfirmCard message={`<script>1</script>\n\n<img src=x onerror=1>\n\n**ok**`} yesLabel="Yes" noLabel="No"
                         onConfirm={vi.fn()} onDecline={vi.fn()} />);
        expect(container.querySelector("script, img")).toBeNull();
        expect(container.querySelector("strong")?.textContent).toBe("ok");
    });
});

describe("links", () => {
    it("open a web address in a new tab without the opener or the referrer", () => {
        const a = bubble("[site](https://example.com/page)").querySelector("a")!;
        expect(a.getAttribute("href")).toBe("https://example.com/page");
        expect(a.getAttribute("target")).toBe("_blank");
        expect(a.getAttribute("rel")).toBe("noopener noreferrer");
    });

    it("leave in-page footnote links alone", () => {
        const c = bubble("Claim.[^1]\n\n[^1]: The source.");
        const refs = Array.from(c.querySelectorAll("a[href^='#']"));
        expect(refs.length).toBeGreaterThan(0);
        for (const a of refs) expect(a.getAttribute("target")).toBeNull();
    });
});

describe("remote images", () => {
    const url = "https://tracker.example/p.png?leak=page-text";

    it("are never loaded: no <img> is created, so the browser makes no request", () => {
        const c = bubble(`![a diagram](${url})`);
        expect(c.querySelector("img")).toBeNull();
        expect(c.innerHTML).not.toContain("src=");
    });

    it("show a link-styled placeholder that names the image", () => {
        const c = bubble(`![a diagram](${url})`);
        const link = c.querySelector("a.md-image-link")!;
        expect(link.textContent).toContain("a diagram");
        expect(link.getAttribute("href")).toBe(url);
        expect(link.getAttribute("target")).toBe("_blank");
        expect(link.getAttribute("rel")).toBe("noopener noreferrer");
    });

    it("fall back to a generic name when there is no alt text", () => {
        const c = bubble(`![](${url})`);
        expect(c.querySelector("a.md-image-link")!.textContent).toMatch(/image/i);
    });

    it("show where the image is, so a click is an informed one", () => {
        const c = bubble(`![a diagram](${url})`);
        expect(c.querySelector("a.md-image-link")!.getAttribute("title")).toContain("tracker.example");
    });

    it("do nothing until clicked: no navigation, no fetch while rendering", () => {
        const open = vi.spyOn(window, "open").mockImplementation(() => null);
        const fetched = vi.spyOn(globalThis, "fetch");
        bubble(`![a diagram](${url})`);
        expect(open).not.toHaveBeenCalled();
        expect(fetched).not.toHaveBeenCalled();
        open.mockRestore(); fetched.mockRestore();
    });

    it.each([
        "![x](data:image/svg+xml;base64,PHN2Zy8+)",
        "![x](javascript:alert(1))",
        "![x](/app/assets/local.png)",
        "![x](file:///etc/passwd)",
    ])("that are not web addresses show only their alt text: %s", (md) => {
        const c = bubble(md);
        expect(c.querySelector("img")).toBeNull();
        expect(c.querySelector("a.md-image-link")).toBeNull();
        expect(c.textContent).toContain("x");
    });

    it("also apply to the confirm card", () => {
        const { container } = render(
            <ConfirmCard message={`![t](${url})`} yesLabel="Yes" noLabel="No" onConfirm={vi.fn()} onDecline={vi.fn()} />);
        expect(container.querySelector("img")).toBeNull();
        expect(container.querySelector("a.md-image-link")).not.toBeNull();
    });

    it("inside a link leave one link, to where the link goes", () => {
        // A badge: [![build](image)](page). A link inside a link is invalid, and the click
        // would likely open the image instead of the page.
        const c = bubble(`[![build](${url})](https://example.com/page)`);
        const links = Array.from(c.querySelectorAll("a"));
        expect(links).toHaveLength(1);
        expect(links[0].getAttribute("href")).toBe("https://example.com/page");
        expect(links[0].textContent).toContain("build");
        expect(c.querySelector("img")).toBeNull();
    });

    it("do not trigger a click handler of their own", () => {
        const c = bubble(`![a diagram](${url})`);
        const link = c.querySelector("a.md-image-link")!;
        // The browser follows the href itself; the click must not be swallowed or rerouted.
        expect(fireEvent.click(link)).toBe(true);
    });
});

describe("every markdown renderer in the app uses the safe components", () => {
    // A new <ReactMarkdown> that forgets the shared components would load remote images again.
    it("passes markdownComponents at every site", () => {
        const sources = import.meta.glob("./components/*.tsx", { query: "?raw", import: "default", eager: true }) as Record<string, string>;
        const missing: string[] = [];
        for (const [file, source] of Object.entries(sources)) {
            if (/\.test\.tsx$/.test(file)) continue;
            for (const m of source.matchAll(/<ReactMarkdown(?=[\s>])[^>]*>/g)) {
                if (!m[0].includes("markdownComponents")) missing.push(`${file}: ${m[0]}`);
            }
        }
        expect(Object.keys(sources).length).toBeGreaterThan(5);   // the glob found the components
        expect(missing).toEqual([]);
    });
});
