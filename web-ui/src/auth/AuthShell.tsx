// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Peter White / axoviq.com

// The frame of every screen shown before the app: the product mark, the card, and the
// copyright line. No version here: nobody is signed in, so the server is not asked for one.

import type { ReactNode } from "react";
import { AboutLine } from "../components/AboutLine";
import { SynthadocLogo } from "../components/SynthadocLogo";

export function AuthShell({ children, inert }: { children: ReactNode; inert?: boolean }) {
    return (
        <main className="auth-screen" inert={inert ? true : undefined}>
            <div className="auth-shell">
                <div className="auth-brand"><SynthadocLogo size={40} /><span>Synthadoc</span></div>
                {children}
                <AboutLine version={null} />
            </div>
        </main>
    );
}
