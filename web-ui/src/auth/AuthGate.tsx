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
import { AuthShell } from "./AuthShell";

type Trouble = { kind: "limited"; retryAfter: number } | { kind: "error" };
type View = { kind: "loading" } | { kind: "off" } | { kind: "signedOut" } | { kind: "user"; me: Me } | Trouble;
type Blocked = { kind: "checking" } | Trouble;

/** The wait or failure, with a retry that opens once the wait is over. Keyed by the caller: a
 *  second 429 is a new answer, with a wait of its own. */
function TroubleNotice({ trouble, onRetry }: { trouble: Trouble; onRetry(): void }) {
    const wait = trouble.kind === "limited" ? trouble.retryAfter : 0;
    const [endsAt] = useState(() => Date.now() + wait * 1000);
    const [now, setNow] = useState(() => Date.now());
    useEffect(() => {
        if (wait === 0) return;
        const timer = setInterval(() => setNow(Date.now()), 1000);
        return () => clearInterval(timer);
    }, [wait]);
    const left = Math.max(0, Math.ceil((endsAt - now) / 1000));
    const retry = useRef<HTMLButtonElement>(null);
    useEffect(() => { if (wait === 0) retry.current?.focus(); }, [wait]);
    return (
        <div className="auth-card">
            {trouble.kind === "limited" ? (
                <>
                    {/* Said once with the wait, and once more at zero; the count itself is for the eyes only. */}
                    <p className="sr-only" role="alert">
                        Too many attempts from this address. You can retry in {wait} seconds.
                    </p>
                    {left === 0 && <p className="sr-only" role="status">You can retry now.</p>}
                    <p aria-hidden="true">
                        Too many attempts from this address. You can retry in {left} s.
                    </p>
                </>
            ) : (
                <p role="alert">Cannot reach the Synthadoc server. Check that it is running, then try again.</p>
            )}
            <button type="button" ref={retry} className="auth-primary" disabled={left > 0} onClick={onRetry}>Retry</button>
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
    const [passwordStatus, setPasswordStatus] = useState<string | null>(null);
    const returnFocus = useRef<HTMLElement | null>(null);   // the account button, for the dialog
    const giveFocusBack = useRef(false);               // when the dialog closes, the cursor returns to its opener
    const focusAsk = useRef(false);                   // after signing in, the cursor goes to the Ask box
    const [troubleSeq, setTroubleSeq] = useState(0);
    const leaving = useRef(false);
    const announce = () => channel.current?.postMessage("changed");

    const apply = useCallback((result: MeResult) => {
        if (result.kind === "limited" || result.kind === "error") {
            // With something of a user on screen it stays covered: nobody is signed out, and
            // nothing of the old user stays usable.
            setView((now) => (now.kind === "user" || now.kind === "off" ? now : result));
            setBlocked(result);
            setTroubleSeq((n) => n + 1);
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
            setPasswordStatus(null);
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
        if (result.ok) { setNotice(null); focusAsk.current = true; announce(); await check(); }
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

    const closePassword = () => {
        giveFocusBack.current = true;
        setChanging(false);
    };

    const submitPassword = async (current: string, next: string): Promise<AuthOutcome> => {
        const result = await changePassword(current, next);
        if (result.ok) {
            if (view.kind === "user" && view.me.mustChangePassword) focusAsk.current = true;
            announce();
            if (!focusAsk.current) { giveFocusBack.current = true; setPasswordStatus("Password changed"); }
            setChanging(false);
            await check();
        }
        return result;
    };

    // Once the dialog is gone and the app behind it is reachable again (no longer inert).
    useEffect(() => {
        if (!changing && giveFocusBack.current) {
            giveFocusBack.current = false;
            returnFocus.current?.focus();
        }
    }, [changing]);

    useEffect(() => {
        if (focusAsk.current && hasApp(view)) {
            focusAsk.current = false;
            document.querySelector<HTMLElement>(".query-input")?.focus();
        }
    }, [view]);

    const me = view.kind === "user" ? view.me : null;
    const trouble = view.kind === "limited" || view.kind === "error" ? view : null;

    return (
        <AuthContext.Provider value={{ me, signOut, openPasswordForm: () => setChanging(true), returnFocusRef: returnFocus, blocked: !!blocked }}>
            {/* A different user gets a new app: nothing on screen or in flight carries over. */}
            {hasApp(view) && (
                <div key={me?.name ?? ""} className="auth-app" inert={blocked || changing ? true : undefined}>{children}</div>
            )}
            {view.kind === "loading" && (
                <AuthShell>
                    <div className="auth-card auth-loading" role="status">
                        <span className="auth-spinner" aria-hidden="true" />
                        <p>Checking your sign-in…</p>
                    </div>
                </AuthShell>
            )}
            {view.kind === "signedOut" && <AuthShell><LoginForm onSubmit={signIn} /></AuthShell>}
            {me?.mustChangePassword && (
                <AuthShell inert={!!blocked}>
                    <PasswordForm forced user={me.name} onSubmit={submitPassword} onSignOut={signOut} />
                </AuthShell>
            )}
            {/* Under the cover during a re-check, not removed: what was typed stays. */}
            {changing && hasApp(view) && (
                <div key={`password-${me?.name ?? ""}`} className="auth-screen auth-overlay" role="dialog"
                     aria-modal="true" aria-labelledby="password-dialog-title" inert={blocked ? true : undefined}
                     onKeyDown={(e) => { if (e.key === "Escape") closePassword(); }}>
                    <PasswordForm forced={false} headingId="password-dialog-title" onSubmit={submitPassword}
                                  onCancel={closePassword} />
                </div>
            )}
            {trouble && <AuthShell><TroubleNotice key={troubleSeq} trouble={trouble} onRetry={recheck} /></AuthShell>}
            {blocked && !trouble && (
                <div className="auth-screen auth-cover">
                    {blocked.kind === "checking"
                        ? <p role="status" aria-label="Checking your sign-in">Checking your sign-in…</p>
                        : <TroubleNotice key={troubleSeq} trouble={blocked} onRetry={recheck} />}
                </div>
            )}
            <p className="sr-only" role="status" aria-live="polite">{passwordStatus}</p>
            {notice && <div className="auth-notice"><p className="error-banner" role="alert">{notice}</p></div>}
        </AuthContext.Provider>
    );
}
