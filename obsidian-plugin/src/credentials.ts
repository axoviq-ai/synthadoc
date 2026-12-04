// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Peter White / axoviq.com
//
// Where the plugin finds its key. The key is never stored in the vault: the plugin settings
// hold only the *path* of a file, read at call time with Node's fs. A vault can be cloned or
// shared, and its settings file with it, so the settings are not trusted: the file is read
// with a size limit and must match a key shape, and an admin key goes only to a loopback URL.
import * as fs from "fs";

export const MAX_KEY_BYTES = 512;
const ADMIN_KEY = /^sda_[A-Za-z0-9_-]{43}$/;
const API_KEY = /^sd_[A-Za-z0-9]+_[A-Za-z0-9_-]{16,}$/;

export interface ConnectionSettings {
    serverUrl: string;
    adminUrl?: string;
    keyFile?: string;
}

let keyFile = "";
// The admin URL the plugin was configured with, once checked to be loopback; "" otherwise.
let adminBase = "";

/** The key in the file, or null: empty, missing, not a plain file, longer than 512 bytes, or
 *  not exactly a key. Reads at most 513 bytes, so a huge file or a device cannot hang it. */
export function readKey(path: string): string | null {
    if (!path) return null;
    let fd: number | null = null;
    try {
        if (!fs.statSync(path).isFile()) return null;        // a directory, device or pipe
        fd = fs.openSync(path, "r");
        const buffer = Buffer.alloc(MAX_KEY_BYTES + 1);
        const read = fs.readSync(fd, buffer, 0, buffer.length, 0);
        if (read > MAX_KEY_BYTES) return null;               // 513 bytes means "too long"
        const text = buffer.subarray(0, read).toString("utf8").replace(/^\uFEFF/, "").trim();
        return ADMIN_KEY.test(text) || API_KEY.test(text) ? text : null;
    } catch {
        return null;
    } finally {
        if (fd !== null) { try { fs.closeSync(fd); } catch { /* nothing to do */ } }
    }
}

export function keyKind(key: string | null): "admin" | "api" | "none" {
    if (key === null) return "none";
    return ADMIN_KEY.test(key) ? "admin" : API_KEY.test(key) ? "api" : "none";
}

/** True for 127.0.0.1, localhost and [::1] over http or https, any port. */
export function isLoopbackUrl(url: string): boolean {
    let parsed: URL;
    try { parsed = new URL(url); } catch { return false; }
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return false;
    return ["127.0.0.1", "localhost", "[::1]"].includes(parsed.hostname);
}

/** Remembers the key file and returns the base URL to use: the admin URL when the key is an
 *  admin key and that URL is loopback, else the server URL. */
export function configureConnection(settings: ConnectionSettings): string {
    keyFile = settings.keyFile ?? "";
    adminBase = "";
    const kind = keyKind(readKey(keyFile));
    const admin = settings.adminUrl ?? "";
    if (kind === "admin" && admin && isLoopbackUrl(admin)) {
        adminBase = admin.replace(/\/$/, "");
        return adminBase;
    }
    return settings.serverUrl;
}

/** Headers for a request to *url*. Re-reads the file on every call, so a rotated key works
 *  without a restart. An admin key goes only to the loopback admin URL the plugin was
 *  configured with, never to any other address, not even another loopback port. */
export function authHeaders(url: string): Record<string, string> {
    const key = readKey(keyFile);
    if (key === null) return {};
    if (keyKind(key) === "admin" && !(adminBase && (url === adminBase || url.startsWith(adminBase + "/")))) {
        return {};
    }
    return { Authorization: `Bearer ${key}` };
}

/** True when requests go to the admin listener (so a connection failure can be explained). */
export function adminListenerInUse(base: string): boolean {
    return adminBase !== "" && base === adminBase;
}

/** Plain words for an authentication failure, or null when the status is not one. */
export function describeAuthFailure(status: number): string | null {
    if (status !== 401) return null;
    if (!keyFile) return "Sign-in needed: set a key file in the plugin settings.";
    if (readKey(keyFile) === null) return "The key file cannot be read or is not a key; check the key file setting.";
    return "The key was refused. If it was rotated, restart the server.";
}

/** For a request that could not connect while the admin URL is in use. */
export function describeAdminDown(): string {
    return "The admin listener is not running; check the server log.";
}
