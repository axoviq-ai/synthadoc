// @vitest-environment happy-dom
// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Peter White / axoviq.com
import { describe, it, expect, afterEach } from "vitest";
import { render, cleanup } from "@testing-library/react";
import { CrossWikiBar } from "./CrossWikiBar";
import { dispatchCrossWiki, type CrossWikiCallbacks } from "../api";

afterEach(cleanup);

describe("CrossWikiBar names the peers that were not read", () => {
    it("does not list an unlinked peer as searched, and says it is not linked", () => {
        const { container } = render(
            <CrossWikiBar state="done" responded={["history"]} offline={[]} unlinked={["ai-research"]} />);
        const text = container.textContent ?? "";
        expect(text).toContain("Searched: history");
        expect(text).not.toContain("Searched: history · ai-research");
        expect(text).toContain("ai-research not linked");
        expect(container.querySelector(".cross-wiki-bar--warn")).not.toBeNull();
    });

    it("keeps offline and not-linked apart when both happen", () => {
        const { container } = render(
            <CrossWikiBar state="done" responded={["a"]} offline={["b"]} unlinked={["c"]} />);
        const text = container.textContent ?? "";
        expect(text).toContain("b offline");
        expect(text).toContain("c not linked");
    });

    it("is unchanged when every peer answered", () => {
        const { container } = render(
            <CrossWikiBar state="done" responded={["a", "b"]} offline={[]} unlinked={[]} />);
        expect(container.textContent).toBe("🌐 Searched: a · b");
        expect(container.querySelector(".cross-wiki-bar--warn")).toBeNull();
    });
});

describe("the wikis_result event carries the unlinked list", () => {
    it("passes it to the callback, and an older server that omits it gives an empty list", () => {
        const seen: string[][][] = [];
        const cb = {
            onWikisResult: (r: string[], o: string[], u: string[]) => { seen.push([r, o, u]); },
        } as unknown as CrossWikiCallbacks;
        dispatchCrossWiki("wikis_result", { responded: ["a"], offline: [], unlinked: ["b"] }, cb);
        dispatchCrossWiki("wikis_result", { responded: ["a"], offline: [] }, cb);
        expect(seen).toEqual([[["a"], [], ["b"]], [["a"], [], []]]);
    });
});
