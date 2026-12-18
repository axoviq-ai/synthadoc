// @vitest-environment happy-dom
// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Peter White / axoviq.com
import { describe, it, expect, vi, afterEach } from "vitest";
import { render, screen, cleanup, fireEvent } from "@testing-library/react";
import { AccountBar } from "./AccountBar";
import { initialOf } from "./initialOf";
import { AuthContext, type Auth } from "./authContext";
import type { Me } from "./authApi";

afterEach(cleanup);

const user = (name = "ann", role = "viewer"): Me => ({ name, role, scopes: ["read"], mustChangePassword: false });

function setup(me: Me | null = user(), over: Partial<Auth> = {}) {
    const auth: Auth = { me, signOut: vi.fn(async () => {}), openPasswordForm: vi.fn(), ...over };
    const ui = (value: Auth) => <AuthContext.Provider value={value}><AccountBar /></AuthContext.Provider>;
    const view = render(ui(auth));
    return { auth, ui, ...view };
}
const trigger = () => document.querySelector<HTMLButtonElement>(".account-button")!;
const items = () => screen.queryAllByRole("menuitem");
const open = () => fireEvent.click(trigger());

describe("what the bar shows", () => {
    it("is absent without a user, as when enforcement is off", () => {
        const { container } = setup(null);
        expect(container.textContent).toBe("");
    });

    it("shows the initial, the name and the role as text", () => {
        setup(user("ann", "operator"));
        expect(document.querySelector(".avatar")!.textContent).toBe("A");
        expect(document.querySelector(".account-button .account-name")!.textContent).toBe("ann");
        expect(document.querySelector(".account-button .role-badge")!.textContent).toBe("operator");
    });

    it("keeps a 40-character name to one line with the whole name in a title", () => {
        const long = "a-very-long-user-name-that-keeps-going-on";
        setup(user(long));
        const name = document.querySelector(".account-button .account-name")!;
        expect(name.getAttribute("title")).toBe(long);
        expect(name.textContent).toBe(long);
    });

    it.each([["alice", "A"], ["éva", "É"], ["😀bob", "😀"], ["  carl ", "C"], ["   ", "?"], ["", "?"]])(
        "initialOf(%j) is %j", (name, initial) => { expect(initialOf(name)).toBe(initial); });
});

describe("the menu", () => {
    it("is a menu button: closed at first, named parts, items for password and sign out", () => {
        setup();
        const t = trigger();
        expect(t.getAttribute("aria-haspopup")).toBe("menu");
        expect(t.getAttribute("aria-expanded")).toBe("false");
        expect(items()).toHaveLength(0);
        open();
        expect(t.getAttribute("aria-expanded")).toBe("true");
        expect(screen.getByRole("menu")).toBeDefined();
        expect(t.getAttribute("aria-controls")).toBe(screen.getByRole("menu").id);
        expect(items().map((i) => i.textContent)).toEqual(["Change password", "Sign out"]);
    });

    it("opening with a click, Enter-style press or ArrowDown focuses the first item; ArrowUp the last", () => {
        setup();
        open();
        expect(document.activeElement).toBe(items()[0]);
        cleanup();
        setup();
        fireEvent.keyDown(trigger(), { key: "ArrowDown" });
        expect(document.activeElement).toBe(items()[0]);
        cleanup();
        setup();
        fireEvent.keyDown(trigger(), { key: "ArrowUp" });
        expect(document.activeElement).toBe(items()[1]);
    });

    it("arrows move through the items and wrap; Home and End jump", () => {
        setup();
        open();
        const [first, last] = items();
        fireEvent.keyDown(first, { key: "ArrowDown" });
        expect(document.activeElement).toBe(last);
        fireEvent.keyDown(last, { key: "ArrowDown" });
        expect(document.activeElement).toBe(first);
        fireEvent.keyDown(first, { key: "ArrowUp" });
        expect(document.activeElement).toBe(last);
        fireEvent.keyDown(last, { key: "Home" });
        expect(document.activeElement).toBe(first);
        fireEvent.keyDown(first, { key: "End" });
        expect(document.activeElement).toBe(last);
    });

    it("Escape closes it and puts the cursor back on the button", () => {
        setup();
        open();
        fireEvent.keyDown(items()[0], { key: "Escape" });
        expect(items()).toHaveLength(0);
        expect(document.activeElement).toBe(trigger());
    });

    it("Tab closes it and lets the cursor move on", () => {
        setup();
        open();
        fireEvent.keyDown(items()[0], { key: "Tab" });
        expect(items()).toHaveLength(0);
    });

    it("a press outside closes it", () => {
        setup();
        open();
        fireEvent.pointerDown(document.body);
        expect(items()).toHaveLength(0);
    });

    it("Change password and Sign out do their one thing and close the menu", () => {
        const { auth } = setup();
        open();
        fireEvent.click(items()[0]);
        expect(auth.openPasswordForm).toHaveBeenCalledTimes(1);
        expect(items()).toHaveLength(0);
        open();
        const signOut = items()[1];
        fireEvent.click(signOut);
        fireEvent.click(signOut);                    // the second press finds the menu gone
        expect(auth.signOut).toHaveBeenCalledTimes(1);
    });

    it("closes when the app behind it is covered by a re-check", () => {
        const { auth, ui, rerender } = setup();
        open();
        expect(trigger().getAttribute("aria-expanded")).toBe("true");
        rerender(ui({ ...auth, blocked: true }));
        expect(trigger().getAttribute("aria-expanded")).toBe("false");
        rerender(ui({ ...auth, blocked: false }));
        expect(trigger().getAttribute("aria-expanded")).toBe("false");
    });
});

describe("what a screen reader hears", () => {
    it("the button says who is signed in even when only the avatar is shown (narrow window)", () => {
        setup(user("ann", "operator"));
        expect(trigger().getAttribute("aria-label")).toBe("ann operator, account menu");
    });
});

describe("initialOf where Intl.Segmenter is missing (Firefox before 125)", () => {
    it("still gives the first character instead of throwing", () => {
        const real = Object.getOwnPropertyDescriptor(Intl, "Segmenter")!;
        Object.defineProperty(Intl, "Segmenter", { value: undefined, configurable: true });   // an older browser
        try {
            expect(initialOf("alice")).toBe("A");
            expect(initialOf("   ")).toBe("?");
        } finally {
            Object.defineProperty(Intl, "Segmenter", real);
        }
    });
});

it("hands the dialog a place to return the cursor to", () => {
    const returnFocusRef = { current: null as HTMLElement | null };
    setup(user(), { returnFocusRef });
    expect(returnFocusRef.current).toBe(trigger());
});
