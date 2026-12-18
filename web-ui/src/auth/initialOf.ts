// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Peter White / axoviq.com

/** The first character a person would see (a whole emoji, an accented letter), upper case. */
export function initialOf(name: string): string {
    const trimmed = name.trim();
    if (!trimmed) return "?";
    // Intl.Segmenter is missing in older browsers (Firefox before 125): fall back to the first code point.
    const first = typeof Intl.Segmenter === "function"
        ? [...new Intl.Segmenter(undefined, { granularity: "grapheme" }).segment(trimmed)][0].segment
        : [...trimmed][0];
    return first.toLocaleUpperCase();
}
