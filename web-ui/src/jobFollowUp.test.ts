// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Paul Chen / axoviq.com
import { describe, it, expect } from "vitest";
import { describeJobOutcome, jobsInText } from "./jobFollowUp";

describe("describeJobOutcome", () => {
    it("lists live pages and offers lint", () => {
        const t = describeJobOutcome({ id: "j1", kind: "ingest" }, "completed",
            { pages_created: ["a"], pages_updated: ["b"], pages_staged: [] }, null);
        expect(t).toContain("Ingest job `j1` finished");
        expect(t).toContain("`a`");
        expect(t).toContain("`b`");
        expect(t).not.toContain("waiting for review");
    });

    it("says staged pages wait for review and that lint will not see them", () => {
        const t = describeJobOutcome({ id: "j1", kind: "ingest" }, "completed",
            { pages_created: ["a", "b"], pages_updated: [], pages_staged: ["a", "b"] }, null);
        expect(t).toContain("2 pages are waiting for review");
        expect(t).toContain("Lint won't see them until they are promoted");
    });

    it("separates live and staged pages in a mixed result", () => {
        const t = describeJobOutcome({ id: "j1", kind: "ingest" }, "completed",
            { pages_created: ["a", "b"], pages_updated: [], pages_staged: ["b"] }, null);
        expect(t).toContain("1 page is waiting for review");
        expect(t).toContain("`a`");
    });

    it("reports a skipped (duplicate) ingest as skipped, not completed", () => {
        const t = describeJobOutcome({ id: "j1", kind: "ingest" }, "skipped", null, "already ingested (same hash)");
        expect(t).toContain("skipped");
        expect(t).toContain("already ingested");
        expect(t).not.toContain("finished");
    });

    it("reports failure with the error", () => {
        const t = describeJobOutcome({ id: "j2", kind: "lint" }, "failed", null, "boom");
        expect(t).toContain("failed");
        expect(t).toContain("boom");
    });

    it("says nothing about candidates for lint and scaffold", () => {
        for (const kind of ["lint", "scaffold"]) {
            const t = describeJobOutcome({ id: "j3", kind }, "completed", { pages_created: [] }, null);
            expect(t).not.toContain("review");
        }
    });
});

describe("jobsInText", () => {
    it("finds the job id and kind in a server reply", () => {
        expect(jobsInText("Ingest job started for `x`.\n\n**Job ID:** `abc123`\n\nUse it"))
            .toEqual([{ id: "abc123", kind: "ingest" }]);
        expect(jobsInText("Lint job started.\n\n**Job ID:** `zz9`")).toEqual([{ id: "zz9", kind: "lint" }]);
        expect(jobsInText("Scaffold job started.\n\n**Job ID:** `s1`")).toEqual([{ id: "s1", kind: "scaffold" }]);
    });
    it("finds nothing in ordinary text", () => {
        expect(jobsInText("Turing was born in 1912.")).toEqual([]);
    });
});
