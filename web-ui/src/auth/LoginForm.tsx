// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Peter White / axoviq.com
import { useRef, useState, type FormEvent } from "react";
import type { AuthOutcome } from "./authApi";

export function LoginForm({ onSubmit }: { onSubmit(username: string, password: string): Promise<AuthOutcome> }) {
    const [username, setUsername] = useState("");
    const [password, setPassword] = useState("");
    const [message, setMessage] = useState<string | null>(null);
    const busy = useRef(false);

    const submit = async (e: FormEvent) => {
        e.preventDefault();
        if (busy.current || !username || !password) return;
        busy.current = true;
        setMessage(null);
        const result = await onSubmit(username, password);
        busy.current = false;
        if (!result.ok) setMessage(result.message);
    };

    return (
        <form className="auth-card" onSubmit={submit}>
            <h1>Sign in to Synthadoc</h1>
            <p className="auth-hint">
                An open-source LLM knowledge compilation engine that turns raw documents into
                structured, local-first wikis.
            </p>
            <label>User name
                <input value={username} onChange={(e) => setUsername(e.target.value)}
                       autoComplete="username" autoCapitalize="none" autoFocus />
            </label>
            <label>Password
                <input type="password" value={password} onChange={(e) => setPassword(e.target.value)}
                       autoComplete="current-password" />
            </label>
            {message && <p className="auth-error" role="alert">{message}</p>}
            <button type="submit" className="auth-primary">Sign in</button>
        </form>
    );
}
