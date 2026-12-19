// @vitest-environment happy-dom
// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Paul Chen / axoviq.com
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { act, renderHook } from "@testing-library/react";

vi.mock("./auth/apiFetch", () => ({ apiFetch: vi.fn() }));
import { apiFetch } from "./auth/apiFetch";
import { useJobFollowUp } from "./useJobFollowUp";

const reply = (body: unknown, ok = true, status = 200) =>
    ({ ok, status, json: async () => body }) as unknown as Response;

beforeEach(() => { vi.useFakeTimers(); localStorage.clear(); vi.mocked(apiFetch).mockReset(); });
afterEach(() => { vi.useRealTimers(); });

describe("useJobFollowUp", () => {
    it("polls until the job completes, appends one result message and refreshes candidates", async () => {
        vi.mocked(apiFetch)
            .mockResolvedValueOnce(reply({ status: "in_progress" }))
            .mockResolvedValue(reply({ status: "completed", result: { pages_created: ["a"], pages_staged: ["a"] } }));
        const append = vi.fn(); const refresh = vi.fn();
        const { result } = renderHook(() => useJobFollowUp(append, refresh));
        act(() => result.current.track({ id: "j1", kind: "ingest" }));
        await act(async () => { await vi.advanceTimersByTimeAsync(2100); });
        expect(append).not.toHaveBeenCalled();
        await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
        expect(append).toHaveBeenCalledTimes(1);
        expect(append.mock.calls[0][0]).toContain("waiting for review");
        expect(refresh).toHaveBeenCalledTimes(1);
        await act(async () => { await vi.advanceTimersByTimeAsync(60000); });
        expect(append).toHaveBeenCalledTimes(1);
    });

    it("reports a job only once even when tracked twice", async () => {
        vi.mocked(apiFetch).mockResolvedValue(reply({ status: "completed", result: { pages_created: [] } }));
        const append = vi.fn();
        const { result } = renderHook(() => useJobFollowUp(append, vi.fn()));
        act(() => { result.current.track({ id: "j1", kind: "lint" }); result.current.track({ id: "j1", kind: "lint" }); });
        await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
        act(() => result.current.track({ id: "j1", kind: "lint" }));  // as after a reload
        await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
        expect(append).toHaveBeenCalledTimes(1);
    });

    it("reports a failed job with its error", async () => {
        vi.mocked(apiFetch).mockResolvedValue(reply({ status: "failed", error: "boom" }));
        const append = vi.fn();
        const { result } = renderHook(() => useJobFollowUp(append, vi.fn()));
        act(() => result.current.track({ id: "j2", kind: "ingest" }));
        await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
        expect(append.mock.calls[0][0]).toContain("boom");
    });

    it("stops quietly when the job is not visible to the caller", async () => {
        vi.mocked(apiFetch).mockResolvedValue(reply({}, false, 404));
        const append = vi.fn();
        const { result } = renderHook(() => useJobFollowUp(append, vi.fn()));
        act(() => result.current.track({ id: "j3", kind: "ingest" }));
        await act(async () => { await vi.advanceTimersByTimeAsync(30000); });
        expect(append).not.toHaveBeenCalled();
        const calls = vi.mocked(apiFetch).mock.calls.length;
        await act(async () => { await vi.advanceTimersByTimeAsync(60000); });
        expect(vi.mocked(apiFetch).mock.calls.length).toBe(calls);
    });

    it("says it is still running after the cap, then stops polling", async () => {
        vi.mocked(apiFetch).mockResolvedValue(reply({ status: "in_progress" }));
        const append = vi.fn();
        const { result } = renderHook(() => useJobFollowUp(append, vi.fn()));
        act(() => result.current.track({ id: "j4", kind: "ingest" }));
        await act(async () => { await vi.advanceTimersByTimeAsync(11 * 60 * 1000); });
        expect(append).toHaveBeenCalledTimes(1);
        expect(append.mock.calls[0][0]).toContain("still running");
    });

    it("stops polling on unmount", async () => {
        vi.mocked(apiFetch).mockResolvedValue(reply({ status: "in_progress" }));
        const { result, unmount } = renderHook(() => useJobFollowUp(vi.fn(), vi.fn()));
        act(() => result.current.track({ id: "j5", kind: "ingest" }));
        unmount();
        const calls = vi.mocked(apiFetch).mock.calls.length;
        await vi.advanceTimersByTimeAsync(60000);
        expect(vi.mocked(apiFetch).mock.calls.length).toBe(calls);
    });
});
