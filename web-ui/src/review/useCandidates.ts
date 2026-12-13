// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Peter White / axoviq.com
import { usePolled } from "../usePolled";
import { listCandidates, type Candidate } from "./reviewApi";

const NONE: Candidate[] = [];
const read = async (): Promise<Candidate[]> => {
    const found = await listCandidates();
    if (!Array.isArray(found)) throw new Error("unexpected answer");
    return found;
};

/** The pages waiting for review. Polled, because an ingest started from chat finishes after
 *  its answer and the UI is not told. */
export function useCandidates(enabled: boolean): { candidates: Candidate[]; refresh(): void } {
    const { value, refresh } = usePolled(enabled, read, NONE);
    return { candidates: value, refresh };
}
