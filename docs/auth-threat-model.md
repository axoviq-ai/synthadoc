# Authentication threat model (v1.6.0)

What sign-in and roles are built to stop, what they rely on, and what they do not cover. It is
the reference behind the [authentication handbook](auth-handbook.md), which says how to run it,
and the authentication section of the [design](design.md#authentication-v160), which says how it
is built.

Authentication is **off by default** (`[auth] enforce = false`): a server with it off behaves as
in 1.5.x and none of this applies. Everything below assumes `enforce = true`.

## What is protected

| Asset | Where it lives |
|---|---|
| The wiki's pages and the answers built from them | the wiki folder, served by the server |
| Who may do what (users, roles, API keys, sessions) | `auth.db` under the secret home, **outside** the wiki folder |
| The local admin key and peer keys | the secret home, owner-only |
| Credentials in transit (passwords, keys, session cookies) | the network between a client and the server |
| The LLM provider key | the environment (`<PROVIDER>_API_KEY`), never the wiki folder |

## Who it defends against

| Actor | What they could try | What stops them |
|---|---|---|
| Someone on the network with no account | Call any route | Every route and MCP tool is refused without a credential, except `/health` and the sign-in page. A route that is not in the scope map is refused to **every** role (default deny), and a test keeps the map complete |
| A signed-in viewer | Write, ingest or run maintenance through chat | Each chat intent and tool names a scope; the router checks the caller's, not the server's. A viewer holds `read` only |
| A contributor | Promote pages, force an ingest, edit a page over MCP, change policy, stop the server, read others' jobs | Those need `operate` or `admin`; `--force` and `synthadoc_write_page` publish directly, so they need `operate`. Jobs and chat sessions are owned by their submitter and hidden from other non-operators |
| A stolen password | Sign in as the user | Passwords are stored as argon2id hashes (scrypt where `argon2-cffi` is missing; either is replaced with the stronger one at next sign-in). Wrong guesses are slowed (1, 2, 4 … 60 seconds per user and address, and per address after 10 failures); nobody is locked out, so the limit cannot be used to lock an admin out. Unknown name and wrong password give the same answer |
| A stolen session cookie | Act as the user | The cookie is `HttpOnly` and `SameSite=Strict` (and `Secure` over HTTPS), expires after 12 hours idle or 7 days, ends at sign-out and at a password change, and a server-side token is stored only as a hash |
| A stolen API key | Act with the key's role | Keys are stored as hashes, shown once, and can be revoked at once; they can expire, and the server warns 14 days before |
| A web page in the user's browser | Use the user's session from another site | Session requests that change anything need a CSRF token **and** the server's own `Origin`; the cookie is `SameSite=Strict`; CORS lists only origins the operator names |
| A reverse proxy in front | Make remote callers look local | Loopback is **not** trusted by itself. Forwarded headers are believed only from a same-machine proxy whose `Host` the operator listed in `allowed_hosts` |
| Another user of the same server machine | Reach the loopback listeners, read the secret files, and read or copy the wiki folder (`audit.db` and logs are readable by default) | The admin listener accepts only the local admin key, proved with an HMAC that is never sent over the wire. The secret home is owner-only. The main port on `127.0.0.1` is open to every account on the machine, so turn sign-in on when anyone else has one; `chmod 700` the wiki folder to keep them out of its files. See *Not covered* |
| A user who makes the server fetch a URL | Reach `127.0.0.1`, cloud metadata or the admin listener through an ingest URL | Every server-side fetch resolves the name and refuses private, loopback and link-local addresses, after redirects too, unless the operator allows private URLs |
| Untrusted text in the wiki | Run script in a signed-in browser | The page renders Markdown through a safe renderer with no raw HTML, under a strict Content-Security-Policy, `frame-ancestors 'none'`, `nosniff` and `no-referrer` |
| An LLM steered by ingested text | Make a viewer's chat do an operator's work | The scope check is on the caller, not the text; changes that overwrite or delete wait for an explicit confirmation |
| A synced or committed wiki folder | Leak hashes or keys | Auth state is not stored in the wiki folder. The folder holds `wiki_id`, the schedules file (its entries carry an integrity tag, so a copied or edited schedule does not run until an admin confirms it), `.synthadoc/audit.db` (sign-in events with user names and client addresses, and user changes; no passwords, hashes or keys) and the logs |

## What it relies on

- **The operating system keeps the secret home private.** Anyone who can read it as the server's
  OS user can use the local admin key and read peer keys.
- **TLS between client and server** when they are on different machines. Without it, passwords,
  keys and cookies cross the network readable. The server refuses sign-in over plain HTTP from
  another machine unless it sees HTTPS (its own, or a trusted same-machine proxy), or the operator
  turns on `allow_plain_http`.
- **The LLM provider and any tunnel you choose.** Page text and questions go to the provider. A
  tunnel such as Cloudflare Tunnel terminates TLS and can read the traffic.
- **The operator.** An admin can do everything, including reading the audit log and creating
  keys. There is no second approver.

## Not covered

These are known limits, not bugs to be fixed in 1.6.0.

- **Per-page access control.** A user with `read` can read every page the wiki serves. Use
  separate wikis for separate audiences. Sensitive sources are retractable but not hidden by role.
- **Multi-factor sign-in and single sign-on.** Passwords and API keys only. Put the server behind a
  proxy that adds them if you need them.
- **Another process on the server's machine.** A local process running as the same OS user, or as
  an administrator, can read the secret home. On a shared host, use a dedicated account.
  Accepted limit: on a machine with other user accounts, one of them can open the wiki's port
  while the server is stopped or restarting, and the local CLI cannot tell it from the server,
  because it does not check the certificate for `127.0.0.1` (the certificate names the public
  address). While the server runs the port is taken, so this cannot happen. The impostor cannot
  read the admin key, which is protected by the HMAC proof, but it could receive an API key the
  CLI was told to send. On a shared host run the CLI only while the server is up, or use a
  dedicated account. Pinning the certificate would close this; it was left out of 1.6.0 for the
  narrow case it covers.
- **The Windows key-file ACL.** The TLS key's permissions are checked on POSIX systems and not on
  Windows (accepted for 1.6.0; a warning that reuses the secret-file ACL reader could be added).
  On Windows keep the key in a folder only the server's account can read.
- **Raw secrets in source URLs.** A URL you ingest may carry a token. It is shown masked, but the
  original is kept so the page can be refetched, so backups and the audit database hold it.
- **Denial of service.** The server limits body size, concurrency and request time, and slows
  repeated bad sign-ins per user and address. It is not built to withstand a flood; put a proxy or
  firewall in front of an exposed server.
- **Several server processes, and no cap on sessions.** The sign-in limit is counted in memory
  in one process, and a user can hold any number of live sessions.
- **Cross-wiki peers** are on the **same machine** and linked by an operator; a link grants
  `read` to one peer, in a key that is never shown. A peer whose TLS is on is reached at
  `127.0.0.1` only in 1.6.0.

## Out of scope for 1.6.0

Per-page ACLs, isolation between tenants inside one wiki, SSO group mapping and hardware-token MFA.

## Related guides

[Authentication handbook](auth-handbook.md) (setup and operation), [Docker deployment guide](docker-deploy.md#f-security) (network access and HTTPS in a container), [design document](design.md#authentication-v160) (how it is built) and [Quick start, Step 28](user-quick-start-guide.md#step-28--share-the-wiki-sign-in-roles-and-https).
