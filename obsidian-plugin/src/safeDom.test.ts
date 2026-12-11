// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 William Johnason / axoviq.com
import { describe, it, expect } from "vitest";
import { readdirSync, readFileSync } from "fs";
import path from "path";
import { renderParts, isSafeHref, type Part } from "./safeDom";

/** A minimal element that records what was built, with no HTML parsing anywhere. */
function fakeEl(tag = "div"): any {
    const el: any = {
        tag, text: "", children: [] as any[], style: {} as Record<string, string>, attr: {} as Record<string, string>,
        empty() { el.children = []; el.text = ""; },
        createEl(childTag: string, opts?: any) {
            const child = fakeEl(childTag);
            child.text = opts?.text ?? "";
            if (opts?.href !== undefined) child.attr.href = opts.href;
            Object.assign(child.attr, opts?.attr ?? {});
            el.children.push(child);
            return child;
        },
    };
    return el;
}

const flat = (el: any): string => el.text + el.children.map(flat).join("");

describe("the plugin never assigns HTML", () => {
    // Anything that parses a string as markup is an injection path in a privileged plugin
    // (it holds the vault and Node's APIs). Text goes through textContent / createEl instead.
    const ALLOWED: string[] = [];   // starts empty; adding to it needs a reason in review
    const FORBIDDEN = /\b(?:innerHTML|outerHTML|insertAdjacentHTML)\b|document\.write\b/;

    it("has no innerHTML, outerHTML or insertAdjacentHTML in the shipped sources", () => {
        const dir = __dirname;
        const offenders: string[] = [];
        for (const name of readdirSync(dir)) {
            if (!name.endsWith(".ts") || name.endsWith(".test.ts") || ALLOWED.includes(name)) continue;
            readFileSync(path.join(dir, name), "utf8").split(/\r?\n/).forEach((line, i) => {
                if (FORBIDDEN.test(line)) offenders.push(`${name}:${i + 1}: ${line.trim()}`);
            });
        }
        expect(offenders).toEqual([]);
    });
});

describe("renderParts", () => {
    it("renders a plain string as text, never as markup", () => {
        const el = fakeEl();
        renderParts(el, `<img src=x onerror=alert(1)> & <script>`);
        expect(flat(el)).toBe(`<img src=x onerror=alert(1)> & <script>`);
        expect(el.children.every((c: any) => c.tag === "span")).toBe(true);
    });

    it("keeps server text inert inside a styled part", () => {
        const el = fakeEl();
        renderParts(el, [{ text: "❌ " , color: "var(--text-error)" }, { text: "</span><b onclick=x>" }]);
        expect(flat(el)).toBe("❌ </span><b onclick=x>");
        expect(el.children[0].style.color).toBe("var(--text-error)");
        expect(el.children.map((c: any) => c.tag)).toEqual(["span", "span"]);
    });

    it("maps bold, italic and code parts to elements and a break to <br>", () => {
        const el = fakeEl();
        const parts: Part[] = [{ text: "a", bold: true }, { text: "b", italic: true }, { text: "c", code: true }, { br: true }, "d"];
        renderParts(el, parts);
        expect(el.children.map((c: any) => c.tag)).toEqual(["strong", "em", "code", "br", "span"]);
    });

    it("replaces earlier content", () => {
        const el = fakeEl();
        renderParts(el, "one");
        renderParts(el, "two");
        expect(flat(el)).toBe("two");
    });

    it("makes a link only for an http or https address", () => {
        const el = fakeEl();
        renderParts(el, [
            { text: "ok", href: "https://llmstxt.org" },
            { text: "bad", href: "javascript:alert(1)" },
            { text: "data", href: "data:text/html,<script>1</script>" },
        ]);
        expect(el.children.map((c: any) => c.tag)).toEqual(["a", "span", "span"]);
        expect(el.children[0].attr.href).toBe("https://llmstxt.org");
        expect(el.children[0].attr.rel).toBe("noopener noreferrer");
        expect(el.children[1].attr.href).toBeUndefined();
    });
});

describe("isSafeHref", () => {
    it.each([
        ["https://example.com/a?b=1", true],
        ["http://localhost:7070", true],
        ["HTTPS://EXAMPLE.COM", true],
        ["javascript:alert(1)", false],
        [" javascript:alert(1)", false],
        ["data:text/html,x", false],
        ["file:///etc/passwd", false],
        ["//evil.example", false],
        ["", false],
    ])("%s -> %s", (href, ok) => {
        expect(isSafeHref(href)).toBe(ok);
    });
});
