// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Paul Chen / axoviq.com

// The words chat posts when a job it started finishes, and how a job is found again in an
// earlier reply. Pure, so both are tested without a browser.

import type { JobRef } from "./api";
import { JOB } from "./jobStatus";

export interface JobResultLike {
    pages_created?: string[];
    pages_updated?: string[];
    pages_staged?: string[];
    warnings?: string[];
}

const KIND_LABEL: Record<string, string> = { ingest: "Ingest", lint: "Lint", scaffold: "Scaffold" };

function slugs(list: string[]): string {
    return list.map((s) => `\`${s}\``).join(", ");
}

function pageCount(n: number): string {
    return n === 1 ? "1 page is" : `${n} pages are`;
}

export function describeJobOutcome(
    job: JobRef,
    status: string,
    result: JobResultLike | null,
    error: string | null,
    mayReview = true,
): string {
    const label = KIND_LABEL[job.kind] ?? "Job";
    if (status === JOB.SKIPPED) {
        return `${label} job \`${job.id}\` was skipped${error ? `: ${error}` : "."}`;
    }
    if (status === JOB.CANCELLED) {
        return `${label} job \`${job.id}\` was cancelled${error ? `: ${error}` : "."}`;
    }
    if (status === JOB.FAILED || status === JOB.DEAD) {
        return `${label} job \`${job.id}\` failed${error ? `: ${error}` : "."}`;
    }
    const lines = [`${label} job \`${job.id}\` finished.`];
    if (job.kind === "ingest" && result) {
        const staged = new Set(result.pages_staged ?? []);
        const touched = [...(result.pages_created ?? []), ...(result.pages_updated ?? [])];
        const live = touched.filter((s) => !staged.has(s));
        if (live.length) lines.push(`Pages written to the wiki: ${slugs(live)}.`);
        if (staged.size) {
            lines.push(
                `${pageCount(staged.size)} waiting for review (${slugs([...staged])}). ` +
                `Lint won't see them until they are promoted. ` +
                (mayReview ? "Use the review chip below to open them." : "A reviewer must promote them."),
            );
        }
        if (!live.length && !staged.size) lines.push("No pages were changed.");
    }
    return lines.join("\n\n");
}

const _JOB_REPLY_RE = /^(Ingest|Lint|Scaffold) job started[\s\S]*?\*\*Job ID:\*\* `([A-Za-z0-9_-]+)`/;

/** The job a server reply started, read back from its text (for replies loaded after a refresh). */
export function jobsInText(text: string): JobRef[] {
    const m = _JOB_REPLY_RE.exec(text);
    return m ? [{ id: m[2], kind: m[1].toLowerCase() }] : [];
}
