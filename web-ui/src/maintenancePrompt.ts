// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 William Johnason / axoviq.com
import type { LifecycleStatus } from "./api";

/** The chat command that lints the wiki and so publishes draft pages. */
export const LINT_COMMAND = "Run lint and report";

const count = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

/** The most urgent maintenance step, worded for the Ask box, or null when there is none.
 *  Same order as _build_pre_prompt on the server; drafts come after orphan pages. */
export function maintenancePrompt(status: LifecycleStatus, drafts: number): string | null {
    const {
        contradicted = 0, stale = 0, orphan = 0, broken_wikilinks: links = 0,
        broken_citations: citations = 0, content_health: health = 0,
    } = status;
    if (contradicted > 0) {
        return `${count(contradicted, "page", "pages")} marked contradicted — run the contradiction resolver to fix them interactively?`;
    }
    if (stale > 0) return `Re-ingest ${count(stale, "stale page", "stale pages")}`;
    if (orphan > 0) return `Run orphan resolver for ${count(orphan, "active orphan page", "active orphan pages")}`;
    // Starts with the command itself: chat only takes it as one from the first word.
    if (drafts > 0) return `${LINT_COMMAND} — ${count(drafts, "draft page", "draft pages")} to publish`;
    if (links > 0) return `${count(links, "broken wikilink", "broken wikilinks")} detected — scan and fix them?`;
    if (citations > 0) {
        return `${count(citations, "broken citation", "broken citations")} detected — run the citation resolver to fix them?`;
    }
    if (health > 0) {
        return `${count(health, "page", "pages")} with content health issues — run the content health resolver?`;
    }
    return null;
}
