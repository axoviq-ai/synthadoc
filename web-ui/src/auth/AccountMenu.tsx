// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Peter White / axoviq.com
import { useAuth } from "./authContext";

/** Who is signed in, at the foot of the sidebar. Nothing while enforcement is off. */
export function AccountMenu() {
    const { me, signOut, openPasswordForm } = useAuth();
    if (!me) return null;
    return (
        <div className="account-menu">
            <div className="account-who">
                <span className="account-name" title={me.name}>{me.name}</span>
                <span className="account-role">{me.role}</span>
            </div>
            <button type="button" onClick={openPasswordForm}>Change password</button>
            <button type="button" onClick={() => { signOut(); }}>Sign out</button>
        </div>
    );
}
