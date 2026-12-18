// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Peter White / axoviq.com

import { copyrightYears, FIRST_RELEASE_YEAR } from "../copyright";

const REPO = "https://github.com/axoviq-ai/synthadoc";
const LINK = { target: "_blank", rel: "noopener noreferrer" } as const;

/** Product, release, copyright and licence on one line. No number when the version is unknown. */
export function AboutLine({ version, showSource = true }: { version: string | null; showSource?: boolean }) {
    return (
        <p className="about-line">
            Synthadoc{version ? ` ${version}` : ""} · © {copyrightYears(FIRST_RELEASE_YEAR, __BUILD_YEAR__)} axoviq.com ·{" "}
            <a href={`${REPO}/blob/main/LICENSE`} {...LINK}>AGPL-3.0 licence</a>
            {showSource && <> · <a href={REPO} {...LINK}>Source</a></>}
        </p>
    );
}
