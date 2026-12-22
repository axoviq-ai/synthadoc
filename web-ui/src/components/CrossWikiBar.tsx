// Copyright (C) 2026 William Johnason / axoviq.com

interface Props {
    state: "searching" | "done" | "idle";
    wikis?: string[];       // querying
    responded?: string[];   // done
    offline?: string[];     // done
    unlinked?: string[];    // done: not linked to this wiki, or the peer refused its key; not read
}

export function CrossWikiBar({ state, wikis, responded, offline, unlinked }: Props) {
    if (state === "idle") return null;
    const offlineMsg = offline && offline.length > 0 ? ` · ⚠ ${offline.join(", ")} offline` : "";
    const unlinkedMsg = unlinked && unlinked.length > 0 ? ` · ⚠ ${unlinked.join(", ")} not linked, ask an admin to link it` : "";
    const warn = offlineMsg + unlinkedMsg;
    const text = state === "searching"
        ? `🌐 Searching: ${wikis?.join(" · ") ?? "…"}`
        : `🌐 Searched: ${responded?.join(" · ") ?? "—"}${warn}`;
    return (
        <div className={`cross-wiki-bar${state === "done" && warn ? " cross-wiki-bar--warn" : ""}`}>
            {text}
        </div>
    );
}
