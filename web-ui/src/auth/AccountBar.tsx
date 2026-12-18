// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Peter White / axoviq.com

// Who is signed in, at the right end of the top bar: initial, name, role, and a menu with
// Change password and Sign out (the WAI-ARIA menu-button pattern). Nothing while enforcement is off.

import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";
import { useAuth } from "./authContext";

const ROLES = ["viewer", "contributor", "operator", "admin"];

/** The first character a person would see (a whole emoji, an accented letter), upper case. */
export function initialOf(name: string): string {
    const trimmed = name.trim();
    if (!trimmed) return "?";
    const first = [...new Intl.Segmenter(undefined, { granularity: "grapheme" }).segment(trimmed)][0].segment;
    return first.toLocaleUpperCase();
}

export function AccountBar() {
    const { me, signOut, openPasswordForm, returnFocusRef, blocked = false } = useAuth();
    const [open, setOpen] = useState(false);
    const [wasBlocked, setWasBlocked] = useState(blocked);
    const [start, setStart] = useState<"first" | "last">("first");
    const root = useRef<HTMLDivElement>(null);
    const trigger = useRef<HTMLButtonElement>(null);
    const menuId = useId();

    // A re-check covers the app (it goes inert): an open menu must not be left behind it.
    if (blocked !== wasBlocked) {
        setWasBlocked(blocked);
        if (blocked) setOpen(false);
    }

    const items = () => [...(root.current?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? [])];

    useEffect(() => {
        if (!open) return;
        const all = items();
        (start === "last" ? all[all.length - 1] : all[0])?.focus();
    }, [open, start]);

    useEffect(() => {
        if (!open) return;
        const away = (e: PointerEvent) => { if (!root.current?.contains(e.target as Node)) setOpen(false); };
        document.addEventListener("pointerdown", away);
        return () => document.removeEventListener("pointerdown", away);
    }, [open]);

    // The password dialog gives the cursor back here when it closes.
    useEffect(() => {
        if (!returnFocusRef) return;
        returnFocusRef.current = trigger.current;
        return () => { returnFocusRef.current = null; };
    }, [returnFocusRef, me]);

    if (!me) return null;

    const role = ROLES.includes(me.role) ? me.role : "viewer";
    const close = (refocus: boolean) => { setOpen(false); if (refocus) trigger.current?.focus(); };

    const onTriggerKey = (e: KeyboardEvent) => {
        if (e.key === "ArrowDown" || e.key === "ArrowUp") {
            e.preventDefault();
            setStart(e.key === "ArrowUp" ? "last" : "first");
            setOpen(true);
        }
    };

    const onMenuKey = (e: KeyboardEvent) => {
        const all = items();
        const at = all.indexOf(document.activeElement as HTMLElement);
        const go = (to: number) => { e.preventDefault(); all[(to + all.length) % all.length]?.focus(); };
        if (e.key === "ArrowDown") go(at + 1);
        else if (e.key === "ArrowUp") go(at - 1);
        else if (e.key === "Home") go(0);
        else if (e.key === "End") go(all.length - 1);
        else if (e.key === "Escape") { e.preventDefault(); close(true); }
        else if (e.key === "Tab") close(false);
    };

    const choose = (action: () => void) => { close(false); action(); };

    return (
        <div className="account-bar" ref={root}>
            <button type="button" ref={trigger} className="account-button" aria-haspopup="menu"
                    aria-expanded={open} aria-controls={menuId}
                    onClick={() => { setStart("first"); setOpen((o) => !o); }} onKeyDown={onTriggerKey}>
                <span className="avatar" aria-hidden="true">{initialOf(me.name)}</span>
                <span className="account-name" title={me.name}>{me.name}</span>
                <span className={`role-badge role-${role}`}>{me.role}</span>
                <span className="chevron" aria-hidden="true">▾</span>
            </button>
            {open && (
                <div id={menuId} role="menu" aria-label="Account" className="account-list" onKeyDown={onMenuKey}>
                    <div className="account-head" role="none">
                        <span className="account-name">{me.name}</span>
                        <span className={`role-badge role-${role}`}>{me.role}</span>
                    </div>
                    <button type="button" role="menuitem" tabIndex={-1} onClick={() => choose(openPasswordForm)}>
                        Change password
                    </button>
                    <hr role="separator" />
                    <button type="button" role="menuitem" tabIndex={-1} onClick={() => choose(() => { signOut(); })}>
                        Sign out
                    </button>
                </div>
            )}
        </div>
    );
}
