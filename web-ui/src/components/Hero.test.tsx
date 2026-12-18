// @vitest-environment happy-dom
// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Peter White / axoviq.com
import { describe, it, expect, afterEach } from "vitest";
import { render, screen, cleanup } from "@testing-library/react";
import { Hero } from "./Hero";

afterEach(cleanup);

describe("Hero copy for a server that can be shared", () => {
    it("says who runs the server and where the wiki lives, not that everything is local", () => {
        const { container } = render(<Hero mode="POWER_USER" resolvedDark />);
        expect(screen.getByText("Self-hosted")).toBeDefined();
        expect(screen.getByText("You run the server; your wiki stays on your machines.")).toBeDefined();
        expect(container.textContent).not.toMatch(/local-first|no third-party/i);
    });

    it("keeps the session mode badge", () => {
        render(<Hero mode="POWER_USER" resolvedDark={false} />);
        expect(screen.getByText("POWER USER")).toBeDefined();
    });
});
