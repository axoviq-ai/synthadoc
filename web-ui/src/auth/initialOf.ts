// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Peter White / axoviq.com

/** The first character a person would see (a whole emoji, an accented letter), upper case. */
export function initialOf(name: string): string {
    const trimmed = name.trim();
    if (!trimmed) return "?";
    const first = [...new Intl.Segmenter(undefined, { granularity: "grapheme" }).segment(trimmed)][0].segment;
    return first.toLocaleUpperCase();
}
