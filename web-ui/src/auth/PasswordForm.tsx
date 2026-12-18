// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Peter White / axoviq.com
import { useRef, useState, type FormEvent } from "react";
import type { AuthOutcome } from "./authApi";

interface Props {
    forced: boolean;                               // a temporary password: nothing else may be done
    user?: string;                                 // who is signed in, shown on the forced screen
    headingId?: string;                            // for a dialog to name itself by the heading
    onSubmit(current: string, next: string): Promise<AuthOutcome>;
    onCancel?(): void;
    onSignOut?(): void;
}

export function PasswordForm({ forced, user, headingId, onSubmit, onCancel, onSignOut }: Props) {
    const [current, setCurrent] = useState("");
    const [next, setNext] = useState("");
    const [again, setAgain] = useState("");
    const [message, setMessage] = useState<string | null>(null);
    const busy = useRef(false);

    const submit = async (e: FormEvent) => {
        e.preventDefault();
        if (busy.current || !current || !next) return;
        if (next !== again) { setMessage("The two new passwords are not the same"); return; }
        busy.current = true;
        setMessage(null);
        const result = await onSubmit(current, next);
        busy.current = false;
        if (!result.ok) setMessage(result.message);
    };

    const field = (label: string, value: string, set: (v: string) => void, autoComplete: string, autoFocus = false) => (
        <label>{label}
            <input type="password" value={value} onChange={(e) => set(e.target.value)} autoComplete={autoComplete} autoFocus={autoFocus} />
        </label>
    );

    return (
        <form className="auth-card" onSubmit={submit}>
            <h1 id={headingId}>{forced ? "Choose a new password" : "Change password"}</h1>
            {forced && user && <p>Signed in as <strong>{user}</strong></p>}
            {forced && <p>Your password was set by an administrator. Choose your own to continue.</p>}
            {field("Current password", current, setCurrent, "current-password", true)}
            {field("New password", next, setNext, "new-password")}
            {field("New password again", again, setAgain, "new-password")}
            <p className="auth-hint">12 to 128 characters; not your user name, a pattern or a common password.</p>
            {message && <p className="auth-error" role="alert">{message}</p>}
            <button type="submit" className="auth-primary">Change password</button>
            {onCancel && <button type="button" onClick={onCancel}>Cancel</button>}
            {onSignOut && <button type="button" className="auth-secondary" onClick={onSignOut}>Sign out</button>}
        </form>
    );
}
