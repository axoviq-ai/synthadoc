// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Peter White / axoviq.com

// Mounts the app only once /auth/me says who is there, unmounts it when nobody is, and keeps
// every tab of this browser on the same user: they share one session cookie.

import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { changePassword, fetchMe, login, logout, type AuthOutcome, type Me, type MeResult } from "./authApi";
import { setAuthHandlers, setAuthSession } from "./apiFetch";
import { AuthContext } from "./authContext";
import { LoginForm } from "./LoginForm";
import { PasswordForm } from "./PasswordForm";

type Trouble = { kind: "limited"; retryAfter: number } | { kind: "error" };
type View = { kind: "loading" } | { kind: "off" } | { kind: "signedOut" } | { kind: "user"; me: Me } | Trouble;
type Blocked = { kind: "checking" } | Trouble;

/** The wait or failure, with a retry that opens once the wait is over. */
function TroubleNotice({ trouble, onRetry }: { trouble: Trouble; onRetry(): void }) {
    const wait = trouble.kind === "limited" ? trouble.retryAfter : 0;
    // Which answer's wait is over: a second 429 is a new answer, with a wait of its own.
    const [waited, setWaited] = useState<Trouble | null>(null);
    const ready = wait === 0 || waited === trouble;
    useEffect(() => {
        if (wait === 0) return;
        const timer = setTimeout(() => setWaited(trouble), wait * 1000);
        return () => clearTimeout(timer);
    }, [trouble, wait]);
    return (
        <div className="auth-card">
            <p role="alert">{wait ? `Too many requests; try again in ${wait} s` : "Could not check your sign-in."}</p>
            <button type="button" className="auth-primary" disabled={!ready} onClick={onRetry}>Retry</button>
        </div>
    );
}

const hasApp = (view: View) => view.kind === "off" || (view.kind === "user" && !view.me.mustChangePassword);

export function AuthGate({ children }: { children: ReactNode }) {
    const [view, setView] = useState<View>({ kind: "loading" });
    const [blocked, setBlocked] = useState<Blocked | null>(null);
    const [changing, setChanging] = useState(false);
    const [notice, setNotice] = useState<string | null>(null);
    const latest = useRef(0);                         // only the newest look at /auth/me counts
    const channel = useRef<BroadcastChannel | null>(null);
    const enforcementOff = useRef(false);
    const leaving = useRef(false);
    const announce = () => channel.current?.postMessage("changed");

    const apply = useCallback((result: MeResult) => {
        if (result.kind === "limited" || result.kind === "error") {
            // With something of a user on screen it stays covered: nobody is signed out, and
            // nothing of the old user stays usable.
            setView((now) => (now.kind === "user" || now.kind === "off" ? now : result));
            setBlocked(result);
            return;
        }
        enforcementOff.current = result.kind === "off";
        if (result.kind === "user") {
            setAuthSession({ name: result.me.name, csrf: result.csrf });
            setView({ kind: "user", me: result.me });
        } else {
            setAuthSession(null);
            setChanging(false);
            setNotice(null);
            setView({ kind: result.kind });
        }
        setBlocked(null);
    }, []);

    const check = useCallback(async () => {
        const turn = ++latest.current;
        const result = await fetchMe();
        if (turn === latest.current) apply(result);
    }, [apply]);

    const recheck = useCallback(() => {
        setBlocked({ kind: "checking" });
        setNotice(null);
        return check();
    }, [check]);

    const signedOut = useCallback(() => {
        latest.current++;
        apply({ kind: "signedOut" });
    }, [apply]);

    useEffect(() => {
        setAuthHandlers({
            onSignedOut: signedOut,
            onUserChanged: () => { recheck(); },
            onRefusedWithoutSession: () => { if (enforcementOff.current) recheck(); },
        });
        const tabs = new BroadcastChannel("synthadoc-auth");
        tabs.onmessage = () => { recheck(); };
        channel.current = tabs;
        check();
        return () => { tabs.close(); channel.current = null; };
    }, [check, recheck, signedOut]);

    const signIn = async (username: string, password: string): Promise<AuthOutcome> => {
        const result = await login(username, password);
        if (result.ok) { setNotice(null); announce(); await check(); }
        return result;
    };

    const signOut = async () => {
        if (leaving.current) return;                  // a double click is one sign-out
        leaving.current = true;
        setNotice(null);
        const turn = latest.current;
        const result = await logout();
        leaving.current = false;
        if (result.ok) { announce(); signedOut(); }
        // 409: enforcement has been turned off, so there is nothing to sign out of.
        else if (result.status === 409) { announce(); recheck(); }
        // Anything that moved on meanwhile (a 401: the session had already ended) has its
        // own screen, and nothing is left to report.
        else if (turn === latest.current) setNotice(`Sign out failed: ${result.message}`);
    };

    const submitPassword = async (current: string, next: string): Promise<AuthOutcome> => {
        const result = await changePassword(current, next);
        if (result.ok) { announce(); setChanging(false); await check(); }
        return result;
    };

    const me = view.kind === "user" ? view.me : null;
    const trouble = view.kind === "limited" || view.kind === "error" ? view : null;

    return (
        <AuthContext.Provider value={{ me, signOut, openPasswordForm: () => setChanging(true) }}>
            {/* A different user gets a new app: nothing on screen or in flight carries over. */}
            {hasApp(view) && (
                <div key={me?.name ?? ""} className="auth-app" inert={blocked ? true : undefined}>{children}</div>
            )}
            {view.kind === "signedOut" && <main className="auth-screen"><LoginForm onSubmit={signIn} /></main>}
            {me?.mustChangePassword && (
                <main className="auth-screen" inert={blocked ? true : undefined}>
                    <PasswordForm forced onSubmit={submitPassword} onSignOut={signOut} />
                </main>
            )}
            {/* Under the cover during a re-check, not removed: what was typed stays. */}
            {changing && hasApp(view) && (
                <div key={`password-${me?.name ?? ""}`} className="auth-screen auth-overlay" inert={blocked ? true : undefined}>
                    <PasswordForm forced={false} onSubmit={submitPassword} onCancel={() => setChanging(false)} />
                </div>
            )}
            {trouble && <main className="auth-screen"><TroubleNotice trouble={trouble} onRetry={recheck} /></main>}
            {blocked && !trouble && (
                <div className="auth-screen auth-cover" role="status" aria-label="Checking your sign-in">
                    {blocked.kind === "checking"
                        ? <p>Checking your sign-in…</p>
                        : <TroubleNotice trouble={blocked} onRetry={recheck} />}
                </div>
            )}
            {notice && <div className="auth-notice"><p className="error-banner" role="alert">{notice}</p></div>}
        </AuthContext.Provider>
    );
}
