// @vitest-environment happy-dom
// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Peter White / axoviq.com
import { describe, it, expect, vi } from "vitest";
import { act, renderHook } from "@testing-library/react";
import { useQueryStream } from "./useQueryStream";

vi.mock("./api", () => ({
    streamQuery: vi.fn(),
    streamCrossWikiQuery: vi.fn(),
}));

import { streamQuery, streamCrossWikiQuery } from "./api";

const UNREACHABLE = "Cannot reach the Synthadoc server. Check that it is running, then try again.";

describe("useQueryStream: the server cannot be reached", () => {
    it("says the server is unreachable when a question cannot be sent", async () => {
        vi.mocked(streamQuery).mockRejectedValue(new TypeError("Failed to fetch"));
        const { result } = renderHook(() => useQueryStream("session-1", vi.fn()));

        await act(async () => {
            await result.current.send("who was Turing?", false, undefined, false);
        });

        expect(result.current.error).toBe(UNREACHABLE);
        expect(result.current.streaming).toBe(false);
    });

    it("says the same for a cross-wiki question", async () => {
        vi.mocked(streamCrossWikiQuery).mockRejectedValue(new TypeError("Failed to fetch"));
        const { result } = renderHook(() => useQueryStream("session-1", vi.fn()));

        await act(async () => {
            await result.current.send("who was Turing?", false, undefined, true);
        });

        expect(result.current.error).toBe(UNREACHABLE);
    });

    it("keeps the generic message for any other failure", async () => {
        vi.mocked(streamQuery).mockRejectedValue(new Error("boom"));
        const { result } = renderHook(() => useQueryStream("session-1", vi.fn()));

        await act(async () => {
            await result.current.send("who was Turing?", false, undefined, false);
        });

        expect(result.current.error).toBe("Unexpected error");
    });
});
