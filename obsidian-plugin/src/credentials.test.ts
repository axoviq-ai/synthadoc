// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Peter White / axoviq.com
import { describe, it, expect, afterEach, beforeEach, vi } from "vitest";
import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import {
    readKey, keyKind, isLoopbackUrl, configureConnection, authHeaders,
    describeAuthFailure, MAX_KEY_BYTES,
} from "./credentials";

const ADMIN = "sda_" + "A1b2C3d4".repeat(5) + "xyz";          // 4 + 43 characters
const API = "sd_0123456789ab_" + "e".repeat(64);
// A byte-order mark, built from its code so no invisible character sits in the source.
const BOM = String.fromCharCode(0xFEFF);
let dir: string;

beforeEach(() => { dir = fs.mkdtempSync(path.join(os.tmpdir(), "sd-key-")); });
afterEach(() => { fs.rmSync(dir, { recursive: true, force: true }); vi.restoreAllMocks(); });

function write(name: string, content: string | Buffer): string {
    const p = path.join(dir, name);
    fs.writeFileSync(p, content);
    return p;
}

describe("readKey", () => {
    it("reads and trims a key with a newline, CRLF or BOM", () => {
        for (const text of [`${ADMIN}\n`, `${ADMIN}\r\n`, `${BOM}${ADMIN}  \r\n`]) {
            expect(readKey(write("k", text))).toBe(ADMIN);
        }
        expect(readKey(write("k2", API))).toBe(API);
    });

    it("is null for an empty, missing or unreadable path", () => {
        expect(readKey("")).toBeNull();
        expect(readKey(path.join(dir, "missing"))).toBeNull();
        expect(readKey(dir)).toBeNull();                                // a directory
    });

    it("reads exactly 512 bytes of a valid key and refuses 513", () => {
        expect(MAX_KEY_BYTES).toBe(512);
        const pad = (n: number) => ADMIN + " ".repeat(n - ADMIN.length);
        expect(readKey(write("a", pad(512)))).toBe(ADMIN);              // exactly at the limit
        expect(readKey(write("b", pad(513)))).toBeNull();               // one byte over
        expect(readKey(write("c", ADMIN + "\n" + "x".repeat(100000)))).toBeNull();
    });

    it("needs the whole content to be a key, not just a prefix", () => {
        for (const bad of [ADMIN + "extra", "sda_short", ADMIN.slice(0, -1), "sda_" + "!".repeat(43),
                           `${ADMIN}\nsecond line`, "sd_", "token " + ADMIN]) {
            expect(readKey(write("bad", bad))).toBeNull();
        }
    });

    it.skipIf(process.platform === "win32")("does not hang on a device file", () => {
        const started = Date.now();
        expect(readKey("/dev/zero")).toBeNull();
        expect(Date.now() - started).toBeLessThan(1000);
    });

    it("never puts the key in a console call or an error", () => {
        const spies = (["log", "info", "warn", "error", "debug"] as const).map(m => vi.spyOn(console, m));
        const p = write("k", ADMIN);
        readKey(p); authHeaders("http://127.0.0.1:17070");
        configureConnection({ serverUrl: "http://127.0.0.1:7070", keyFile: p });
        for (const s of spies) expect(JSON.stringify(s.mock.calls)).not.toContain(ADMIN);
    });
});

describe("keyKind and isLoopbackUrl", () => {
    it("tells the kinds apart by shape", () => {
        expect(keyKind(ADMIN)).toBe("admin");
        expect(keyKind(API)).toBe("api");
        expect(keyKind(null)).toBe("none");
    });

    it("accepts only loopback hosts", () => {
        for (const ok of ["http://127.0.0.1:17070", "http://localhost:1", "https://[::1]:9", "http://127.0.0.1"]) {
            expect(isLoopbackUrl(ok)).toBe(true);
        }
        for (const bad of ["http://evil.example", "http://127.0.0.1.evil.example:1", "http://evil.example/127.0.0.1",
                           "http://localhost.evil.example", "http://192.168.1.5:7070", "not a url", "ftp://127.0.0.1"]) {
            expect(isLoopbackUrl(bad)).toBe(false);
        }
    });
});

describe("configureConnection and authHeaders", () => {
    const settings = (keyFile: string, adminUrl = "http://127.0.0.1:17070") =>
        ({ serverUrl: "http://127.0.0.1:7070", adminUrl, keyFile });

    it("uses the admin URL only for an admin key and a loopback admin URL", () => {
        expect(configureConnection(settings(write("a", ADMIN)))).toBe("http://127.0.0.1:17070");
        expect(configureConnection(settings(write("b", API)))).toBe("http://127.0.0.1:7070");
        expect(configureConnection(settings(""))).toBe("http://127.0.0.1:7070");
    });

    it("sends a user key to an https server URL (a plugin on another machine, behind built-in TLS)", () => {
        const url = "https://wiki.example.com";
        const base = configureConnection({ serverUrl: url, keyFile: write("u", API) });
        expect(base).toBe(url);
        expect(authHeaders(`${url}/status`)).toEqual({ Authorization: `Bearer ${API}` });
    });

    it("never sends an admin key to an https server URL", () => {
        const url = "https://wiki.example.com";
        configureConnection({ serverUrl: url, keyFile: write("a2", ADMIN) });
        expect(authHeaders(`${url}/status`)).toEqual({});
    });

    it("sends no admin key to a non-loopback admin URL (a hostile vault)", () => {
        const base = configureConnection(settings(write("a", ADMIN), "http://evil.example:17070"));
        expect(base).toBe("http://127.0.0.1:7070");
        expect(authHeaders("http://evil.example:17070")).toEqual({});
        expect(authHeaders(base)).toEqual({});                          // not even to the server URL
    });

    it("sends the key as a bearer header and re-reads the file on every call (rotation)", () => {
        const p = write("k", ADMIN);
        configureConnection(settings(p));
        expect(authHeaders("http://127.0.0.1:17070")).toEqual({ Authorization: `Bearer ${ADMIN}` });
        const rotated = "sda_" + "Z9y8X7w6".repeat(5) + "abc";
        fs.writeFileSync(p, rotated);
        expect(authHeaders("http://127.0.0.1:17070")).toEqual({ Authorization: `Bearer ${rotated}` });
        fs.rmSync(p);
        expect(authHeaders("http://127.0.0.1:17070")).toEqual({});
    });

    it("sends an ordinary API key to the user's own server URL", () => {
        configureConnection(settings(write("k", API)));
        expect(authHeaders("http://wiki.lan:7070")).toEqual({ Authorization: `Bearer ${API}` });
    });
});

describe("describeAuthFailure", () => {
    it("explains a 401 with and without a key file", () => {
        configureConnection({ serverUrl: "http://127.0.0.1:7070", keyFile: write("k", ADMIN) });
        expect(describeAuthFailure(401)).toMatch(/refused.*restart the server/i);
        configureConnection({ serverUrl: "http://127.0.0.1:7070", keyFile: "" });
        expect(describeAuthFailure(401)).toMatch(/key file/i);
        expect(describeAuthFailure(404)).toBeNull();
    });

    it("says so when the key file cannot be read", () => {
        configureConnection({ serverUrl: "http://127.0.0.1:7070", keyFile: path.join(dir, "missing") });
        expect(describeAuthFailure(401)).toMatch(/cannot be read|unreadable/i);
    });
});
