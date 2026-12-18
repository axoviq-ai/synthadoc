// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Peter White / axoviq.com

// Every request of the web UI goes through apiFetch. With a signed-in session it adds the
// CSRF token and notices when the session is gone or has become someone else's. Without one
// (enforcement off) it is plain fetch.

import { fetchMe, waitSeconds } from "./authApi";

export interface AuthSession { name: string; csrf: string }
export interface AuthHandlers {
    onSignedOut(): void;
    onUserChanged(): void;
    onRefusedWithoutSession(): void;           // a 401 while nobody is signed in
}

let session: AuthSession | null = null;          // memory only: never storage, never a log
let handlers: AuthHandlers = { onSignedOut() {}, onUserChanged() {}, onRefusedWithoutSession() {} };

export function setAuthSession(next: AuthSession | null): void { session = next; }
export function setAuthHandlers(next: AuthHandlers): void { handlers = next; }

// The server ends every session before the browser has the new cookie, so while this tab is
// changing the password a refusal of anything else says nothing about who is signed in.
let passwordChanges = 0;

async function send(input: string, init: RequestInit | undefined, csrf: string | null): Promise<Response> {
    let options = init;
    if (csrf !== null) {
        const headers = new Headers(init?.headers);
        headers.set("X-CSRF-Token", csrf);
        options = { ...init, headers };
    }
    const changingPassword = input === "/auth/password";
    if (changingPassword) passwordChanges++;
    try {
        return await fetch(input, options);
    } finally {
        if (changingPassword) passwordChanges--;
    }
}

/** A 401 may answer a request sent before the session was replaced, by signing in again here
 *  or in another tab. /auth/me says what is true now. */
async function confirmRefusal(used: AuthSession): Promise<void> {
    const now = await fetchMe();
    if (passwordChanges > 0) return;
    if (now.kind === "signedOut") handlers.onSignedOut();
    else if (now.kind === "off" || (now.kind === "user" && now.me.name !== used.name)) handlers.onUserChanged();
    else if (now.kind === "user" && session?.name === used.name) session = { name: used.name, csrf: now.csrf };
}

export async function apiFetch(input: string, init?: RequestInit): Promise<Response> {
    const method = (init?.method ?? "GET").toUpperCase();
    const changes = method !== "GET" && method !== "HEAD";
    const used = session;
    let resp = await send(input, init, used && changes ? used.csrf : null);
    if (!used) {
        // Enforcement may have been turned on under a page that was loaded without it.
        if (resp.status === 401) handlers.onRefusedWithoutSession();
        return resp;
    }
    if (passwordChanges > 0) return resp;
    if (resp.status === 403 && changes) {
        // Another tab may have signed in again and rotated the session. A changed token means
        // the refusal came before the request ran, so repeating it once is safe.
        const now = await fetchMe();
        if (now.kind === "signedOut") handlers.onSignedOut();
        else if (now.kind === "user" && now.me.name !== used.name) handlers.onUserChanged();
        else if (now.kind === "user" && now.csrf !== used.csrf) {
            session = { name: used.name, csrf: now.csrf };
            resp = await send(input, init, now.csrf);
        }
    }
    if (resp.status === 401) await confirmRefusal(used);
    return resp;
}

/** What to show for a failed response. */
export function errorText(resp: Response): string {
    const header = resp.status === 429 ? resp.headers.get("Retry-After") : null;
    return header !== null ? `Too many requests; try again in ${waitSeconds(header)} s` : `HTTP ${resp.status}`;
}
