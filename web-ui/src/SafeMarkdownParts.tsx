// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 William Johnason / axoviq.com
import { createContext, useContext, type ComponentProps } from "react";
import type { ExtraProps } from "react-markdown";

// How every <ReactMarkdown> in the app renders links and images (see markdownComponents.ts).
//
// The text can come from a wiki page, an ingested web page or an LLM, so it is untrusted.
// react-markdown already drops raw HTML and javascript: addresses. These two close the rest:
//
//  * A web link opens in a new tab with neither the opener nor the referrer.
//  * An image is never fetched. A remote image is a request the browser makes for whoever
//    wrote the markdown: a tracking pixel, or page text carried out in the address. It shows as
//    a link that names the image; the request happens only if the reader clicks it. (The page's
//    Content-Security-Policy refuses remote images as well, in case this is ever bypassed.)

const isWebAddress = (url: unknown): url is string => typeof url === "string" && /^https?:\/\//i.test(url);

// A linked image (a badge: [![x](image)](page)) must not become a link inside a link, so an
// image asks whether it is already inside one.
const InsideLink = createContext(false);

// eslint-disable-next-line @typescript-eslint/no-unused-vars -- `node` is react-markdown's, not an attribute
export function SafeLink({ node: _node, href, children, ...rest }: ComponentProps<"a"> & ExtraProps) {
    if (isWebAddress(href)) {
        return (
            <a {...rest} href={href} target="_blank" rel="noopener noreferrer">
                <InsideLink.Provider value>{children}</InsideLink.Provider>
            </a>
        );
    }
    // in-page footnote links and the like
    return <a {...rest} href={href}><InsideLink.Provider value>{children}</InsideLink.Provider></a>;
}

export function SafeImage({ src, alt }: ComponentProps<"img"> & ExtraProps) {
    const name = (alt ?? "").trim();
    const linked = useContext(InsideLink);
    if (!isWebAddress(src)) return <span>{name}</span>;
    if (linked) return <span>🖼 {name || "image"}</span>;      // the click follows the link
    let host = "";
    try { host = new URL(src).host; } catch { /* the title just omits the host */ }
    return (
        <a className="md-image-link" href={src} target="_blank" rel="noopener noreferrer"
           title={host ? `Open the image from ${host} in a new tab` : "Open the image in a new tab"}>
            🖼 {name || "image"}
        </a>
    );
}
