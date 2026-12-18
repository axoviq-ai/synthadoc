// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Peter White / axoviq.com

// What the server says about itself, for the footer. /status is behind sign-in (and open when
// enforcement is off), so a signed-out screen never calls this. Any failure is just "no number".

import { useEffect, useState } from "react";
import { apiFetch } from "./auth/apiFetch";

export function useAbout(): { version: string | null } {
    const [version, setVersion] = useState<string | null>(null);
    useEffect(() => {
        let gone = false;
        (async () => {
            try {
                const response = await apiFetch("/status");
                if (!response.ok) return;
                const body = await response.json();
                if (!gone && typeof body?.version === "string") setVersion(body.version);
            } catch { /* the footer works without a number */ }
        })();
        return () => { gone = true; };
    }, []);
    return { version };
}
