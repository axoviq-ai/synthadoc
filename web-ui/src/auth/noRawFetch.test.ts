// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Peter White / axoviq.com
import { describe, it, expect } from "vitest";

const sources = import.meta.glob("../**/*.{ts,tsx}", { query: "?raw", import: "default", eager: true });

describe("requests", () => {
    it("all go through apiFetch", () => {
        const raw = Object.entries(sources as Record<string, string>)
            .filter(([path]) => !path.startsWith("./") && !/\.test\.tsx?$/.test(path))
            .filter(([, text]) => /(?<![\w.])fetch\(/.test(text))
            .map(([path]) => path);
        expect(Object.keys(sources).length).toBeGreaterThan(10);
        expect(raw).toEqual([]);
    });
});
