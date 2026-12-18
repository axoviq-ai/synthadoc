// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Peter White / axoviq.com
import { createContext, useContext, type RefObject } from "react";
import type { Me } from "./authApi";

export interface Auth {
    me: Me | null;                     // null: enforcement is off
    signOut(): Promise<void>;
    openPasswordForm(): void;
    /** Where the cursor goes when the password dialog closes: the account button sets it. */
    returnFocusRef?: RefObject<HTMLElement | null>;
    /** True while a re-check covers the app (it is inert); open menus close. */
    blocked?: boolean;
}

export const AuthContext = createContext<Auth>({
    me: null, signOut: async () => {}, openPasswordForm: () => {},
});

export const useAuth = () => useContext(AuthContext);

/** Whether to offer a control. The server decides what is allowed; this only hides. */
export function useCan(scope: "write" | "operate"): boolean {
    const { me } = useAuth();
    return me === null || me.scopes.includes(scope);
}
