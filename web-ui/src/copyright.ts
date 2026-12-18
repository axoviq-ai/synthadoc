// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Peter White / axoviq.com

/** The year of the first public release: the start of the copyright range. */
export const FIRST_RELEASE_YEAR = 2026;

/** "2026" in the first year, then "2026–<build year>". The build year is fixed at build time. */
export function copyrightYears(first: number, build: number): string {
    return build > first ? `${first}–${build}` : String(first);
}
