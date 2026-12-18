// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Peter White / axoviq.com

// Reads index.css and checks the colour pairs the UI really uses (WCAG 2.x: 4.5:1 for text,
// 3:1 for the border of an input) in both themes. Computed, not judged by eye.

/// <reference types="node" />
import { readFileSync } from "node:fs";
import { describe, it, expect } from "vitest";

const css = readFileSync(new URL("./index.css", import.meta.url), "utf-8").replace(/\/\*[\s\S]*?\*\//g, "");

/** The text between the braces that follow the first occurrence of `marker`. */
function block(marker: string): string {
    const start = css.indexOf(marker);
    if (start < 0) throw new Error(`no block: ${marker}`);
    let depth = 0;
    for (let i = css.indexOf("{", start); i < css.length; i++) {
        if (css[i] === "{") depth++;
        else if (css[i] === "}" && --depth === 0) return css.slice(css.indexOf("{", start) + 1, i);
    }
    throw new Error(`unclosed block: ${marker}`);
}

function tokens(text: string): Record<string, string> {
    const out: Record<string, string> = {};
    for (const m of text.matchAll(/--([\w-]+):\s*([^;]+);/g)) out[m[1]] = m[2].trim().replace(/\s+/g, " ");
    return out;
}

const DARK = tokens(block(":root {"));
const LIGHT_EXPLICIT = tokens(block(':root[data-theme="light"] {'));
const LIGHT_MEDIA = tokens(block(':root:not([data-theme="dark"]) {'));
const THEMES = { dark: DARK, light: { ...DARK, ...LIGHT_EXPLICIT } } as const;

type Rgba = [number, number, number, number];

function parse(value: string): Rgba {
    const hex = value.match(/^#([0-9a-f]{3}|[0-9a-f]{6})$/i);
    if (hex) {
        const h = hex[1].length === 3 ? hex[1].replace(/./g, "$&$&") : hex[1];
        return [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16)).concat(1) as Rgba;
    }
    const rgba = value.match(/^rgba?\(([^)]+)\)$/);
    if (rgba) {
        const p = rgba[1].split(",").map((s) => parseFloat(s));
        return [p[0], p[1], p[2], p[3] ?? 1];
    }
    throw new Error(`cannot read colour: ${value}`);
}

function over(top: Rgba, base: Rgba): Rgba {
    const a = top[3];
    return [0, 1, 2].map((i) => top[i] * a + base[i] * (1 - a)).concat(1) as Rgba;
}

function luminance([r, g, b]: Rgba): number {
    const f = (c: number) => { const s = c / 255; return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4; };
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
}

function ratio(a: Rgba, b: Rgba): number {
    const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
    return (hi + 0.05) / (lo + 0.05);
}

type Theme = keyof typeof THEMES;
const tok = (theme: Theme, name: string) => parse(THEMES[theme][name] ?? (() => { throw new Error(`missing token --${name} (${theme})`); })());

/** The surfaces text sits on. Translucent layers are composited over what is under them. */
function surface(theme: Theme, name: string): Rgba {
    switch (name) {
        case "page": return tok(theme, "bg-page");
        case "sidebar": return tok(theme, "bg-sidebar");
        case "card": return tok(theme, "bg-card");
        case "secondary": return tok(theme, "bg-secondary");
        case "warning": return tok(theme, "bg-warning");
        case "dock": return over(tok(theme, "dock-bg"), tok(theme, "bg-page"));
        case "sidebarFooter": return over(tok(theme, "footer-bg"), tok(theme, "bg-sidebar"));
        case "heroBadge": return over(tok(theme, "accent-badge"), tok(theme, "bg-page"));
        default: throw new Error(`unknown surface ${name}`);
    }
}

const TEXT: [string, string, string][] = [
    // [token, surface, what it is]
    ["text-primary", "page", "body text"], ["text-secondary", "card", "secondary text"],
    ["text-muted", "page", "muted text"], ["text-muted", "card", "chips, hints"], ["text-muted", "sidebar", "account role"],
    ["text-faint", "page", "section labels, citations"], ["text-faint", "sidebarFooter", "Open Source link"],
    ["text-dim", "sidebarFooter", "wiki name"], ["text-dim", "dock", "input tip"], ["text-dim", "sidebar", "history time"],
    ["text-ghost", "dock", "keyboard hint"],
    ["warning-text", "warning", "gap title"], ["warning-text", "card", "review 'replaces'"], ["warning-text", "secondary", "cross-wiki warning"],
    ["danger-text", "card", "error text"], ["danger-text", "page", "error banner"],
    ["accent-text-soft", "heroBadge", "hero mode badge"],
];

describe.each(["dark", "light"] as Theme[])("%s theme", (theme) => {
    it.each(TEXT)("--%s on %s reaches 4.5:1 (%s)", (token, surf) => {
        expect(ratio(tok(theme, token), surface(theme, surf))).toBeGreaterThanOrEqual(4.5);
    });

    it("input borders reach 3:1 against their field", () => {
        expect(ratio(tok(theme, "border-input"), surface(theme, "card"))).toBeGreaterThanOrEqual(3);
    });

    it.each(["viewer", "contributor", "operator", "admin"])("role badge %s reaches 4.5:1", (role) => {
        const bg = over(tok(theme, `role-${role}-bg`), surface(theme, "secondary"));
        expect(ratio(tok(theme, `role-${role}-fg`), bg)).toBeGreaterThanOrEqual(4.5);
    });
});

describe("the two light blocks", () => {
    it("define the same tokens with the same values", () => {
        expect(LIGHT_MEDIA).toEqual(LIGHT_EXPLICIT);
    });
});

describe("hard-coded warning and error colours", () => {
    it("are not used as text colours outside the token blocks", () => {
        const rules = css.replace(/:root[^{]*\{[^}]*\}/g, "");
        const bad = [...rules.matchAll(/(?:^|[;{\s])color:\s*(#(?:f59e0b|d97706|ef4444|f87171))/gi)].map((m) => m[1]);
        expect(bad).toEqual([]);
    });
});

/** The declarations of the first rule whose selector is exactly `selector`. */
function rule(selector: string): string {
    const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const m = css.match(new RegExp(`(?:^|\\})\\s*${escaped}\\s*\\{([^}]*)\\}`));
    if (!m) throw new Error(`no rule for ${selector}`);
    return m[1];
}

describe("focus and input borders", () => {
    it("shows a visible focus ring on everything keyboard-reachable", () => {
        expect(rule(":focus-visible")).toMatch(/outline:\s*2px solid var\(--focus-ring\)/);
    });

    it.each([".query-input:focus", ".settings-input:focus"])("%s does not remove the outline", (selector) => {
        expect(rule(selector)).not.toMatch(/outline:\s*none/);
    });

    it.each([".query-input", ".settings-input", ".auth-card input", ".review-tools input"])(
        "%s uses the input border token on a card-coloured field", (selector) => {
            const body = rule(selector);
            expect(body).toContain("var(--border-input)");
            expect(body).toMatch(/background:\s*var\(--bg-card\)/);
        });
});

describe("type floor on the screens this step touches", () => {
    it.each([".history-time", ".session-turn-badge", ".sidebar-wiki-name", ".input-keyboard-hint"])(
        "%s is at least 0.75rem", (selector) => {
            const size = rule(selector).match(/font-size:\s*([\d.]+)rem/);
            expect(size).not.toBeNull();
            expect(parseFloat(size![1])).toBeGreaterThanOrEqual(0.75);
        });
});
