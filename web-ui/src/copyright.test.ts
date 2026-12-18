// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Peter White / axoviq.com
import { describe, it, expect } from "vitest";
import { copyrightYears, FIRST_RELEASE_YEAR } from "./copyright";

describe("copyrightYears", () => {
    it("the first release year is 2026", () => {
        expect(FIRST_RELEASE_YEAR).toBe(2026);
    });
    it("gives one year when the build year is the first year", () => {
        expect(copyrightYears(2026, 2026)).toBe("2026");
    });
    it("gives a range with an en dash after the first year", () => {
        expect(copyrightYears(2026, 2028)).toBe("2026–2028");
    });
    it("never shows a range that runs backwards", () => {
        expect(copyrightYears(2026, 2025)).toBe("2026");
    });
});
