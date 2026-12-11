// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 William Johnason / axoviq.com
/**
 * Writing text into the DOM without ever parsing it as markup.
 *
 * The plugin runs with the whole vault and Node's APIs, and much of what it shows comes from
 * somewhere else: a server error message, a page slug, a file name, an LLM verdict. Handing
 * any of that to an HTML-parsing property lets a string like `<img src=x onerror=...>` run code.
 * Everything here builds elements with createEl, so text stays text. A test fails if any
 * HTML-parsing property is used in the shipped sources.
 */

/** One piece of a status line. A bare string is plain text. */
export type Part =
    | string
    | { br: true }
    | { text: string; href: string }
    | { text: string; bold?: boolean; italic?: boolean; code?: boolean; color?: string; size?: string };

/** Only web addresses become links; javascript:, data:, file: and relative forms do not. */
export function isSafeHref(href: string): boolean {
    return /^https?:\/\//i.test(href);
}

/**
 * Replace the content of `el` with `parts`. Strings and part text are set with createEl's
 * `text` option (textContent), so nothing in them is interpreted.
 */
export function renderParts(el: HTMLElement, parts: string | Part[]): void {
    el.empty();
    for (const part of typeof parts === "string" ? [parts] : parts) {
        if (typeof part === "string") {
            el.createEl("span", { text: part });
        } else if ("br" in part) {
            el.createEl("br");
        } else if ("href" in part) {
            if (isSafeHref(part.href)) {
                el.createEl("a", { text: part.text, href: part.href, attr: { rel: "noopener noreferrer" } });
            } else {
                el.createEl("span", { text: part.text });
            }
        } else {
            const tag = part.bold ? "strong" : part.italic ? "em" : part.code ? "code" : "span";
            const child = el.createEl(tag, { text: part.text });
            if (part.color) child.style.color = part.color;
            if (part.size) child.style.fontSize = part.size;
        }
    }
}
