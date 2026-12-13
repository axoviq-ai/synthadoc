// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 William Johnason / axoviq.com
import { describe, it, expect } from "vitest";
import { maintenancePrompt } from "./maintenancePrompt";

const ALL = { contradicted: 1, stale: 1, orphan: 1, broken_wikilinks: 1, broken_citations: 1, content_health: 1 };

describe("maintenancePrompt", () => {
    it("asks for lint when drafts are the most urgent thing", () => {
        expect(maintenancePrompt({ broken_wikilinks: 1 }, 2)).toBe("Run lint and report — 2 draft pages to publish");
        expect(maintenancePrompt({}, 1)).toBe("Run lint and report — 1 draft page to publish");
    });

    it("puts drafts after contradicted, stale and orphan pages", () => {
        expect(maintenancePrompt(ALL, 3)).toMatch(/contradiction resolver/);
        expect(maintenancePrompt({ ...ALL, contradicted: 0 }, 3)).toMatch(/Re-ingest 1 stale/);
        expect(maintenancePrompt({ ...ALL, contradicted: 0, stale: 0 }, 3)).toMatch(/orphan resolver/);
        expect(maintenancePrompt({ ...ALL, contradicted: 0, stale: 0, orphan: 0 }, 3)).toMatch(/^Run lint and report/);
    });

    it("has nothing to say for a healthy wiki", () => {
        expect(maintenancePrompt({}, 0)).toBeNull();
    });
});
