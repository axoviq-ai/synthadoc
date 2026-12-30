# Authentication handbook

This is the one place to go to turn on sign-in for a Synthadoc wiki and run it afterwards. It is
ordered by what you do, not by feature. Where a step differs between a server on your own machine
("host") and one in a container ("Docker"), both are shown.

**Related guides:** [Quick start, Step 28](user-quick-start-guide.md#step-28--share-the-wiki-sign-in-roles-and-https) (the short
walkthrough), [Step 18](user-quick-start-guide.md#step-18--configure-candidates-staging) (staging, which fills the Review
tab), the [Docker deployment guide](docker-deploy.md#users-and-api-keys-sign-in-on) (running these commands in a
container), the [threat model](auth-threat-model.md) and the [design document](design.md#authentication-v160).

**Contents**

1. [Concepts](#1-concepts)
2. [Use cases](#2-use-cases)
3. [Roles](#3-roles)
4. [Admin setup, in order](#4-admin-setup-in-order)
5. [Each role's first day](#5-each-roles-first-day)
6. [TLS for `serve`](#6-tls-for-serve)
7. [Cross-wiki](#7-cross-wiki)
8. [Docker and host differences](#8-docker-and-host-differences)
9. [Operating it](#9-operating-it)
10. [Upgrading from 1.5.x](#10-upgrading-from-15x)
11. [Troubleshooting](#11-troubleshooting)
12. [Security notes](#12-security-notes)

---

## 1. Concepts

**Why.** By default a Synthadoc server answers anyone who can reach its port. That is right for a
wiki only you use, on your own machine. As soon as other people, scripts or another machine reach
it, turn on authentication so that each of them proves who they are and can do only what their job
needs.

**Three kinds of credential.**

| Credential | Who uses it | Where it works |
|---|---|---|
| **Password** (a user account) | People, in the web UI | Sign-in page; the browser keeps a session cookie |
| **API key** (`sd_<12 hex>_<64 hex>`) | Scripts, CI, REST clients, MCP clients, the [Python SDK](../sdk/python/README.md) (beta) and other programs that call the server over the network | `Authorization: Bearer <key>` |
| **Local admin key** (`sda_…`) | The CLI and the Obsidian plugin **on the machine that runs the server** (Obsidian is the server administrator's tool; teammates use the web UI) | Only the server's second, loopback-only *admin listener* |

Each user and each key has a **role** (section 3). Passwords and keys are never stored in plain
text: a password is kept as an argon2id hash (scrypt where argon2 is not available) and a key as a
hash of its secret. A key is shown once, when it is made.

**Roles protect what goes through the server.** Anyone who can read or write the wiki folder itself (a shared drive, a synced folder, another account on the machine) can read and change pages, `config.toml` and `audit.db` with no sign-in, role check, review or audit entry. Keep the folder on the server and give people the web UI.

**Where the secrets live.** Users, keys and the local admin key are kept in a per-user *secret
home* (`~/.synthadoc`, or `$SYNTHADOC_HOME`), **outside the wiki folder**, because a wiki folder
is often synced or committed to git. The wiki folder only holds a small id file
(`.synthadoc/wiki_id`) that ties it to its secrets.

**What turning it on changes (`[auth] enforce = true`).**

- Every request needs a credential. Without one the server answers `401`.
- A credential that is valid but not allowed to do something gets `403 Not permitted`.
- The CLI on the server's machine keeps working with no setup: it uses the local admin key.
- Chat sessions, jobs, scheduled runs and cross-wiki calls are tied to who made them.

**What it leaves alone.** Enforcement is **off** by default for every wiki, including wikis
upgraded from 1.5.x. Nothing changes until you turn it on, and you can turn it off again
([rollback](#rolling-back)).

---

## 2. Use cases

| You want | Turn it on? | Topology |
|---|---|---|
| A personal wiki that stays on your machine | **No.** Leave it off. | Loopback only (the default) |
| An intranet wiki a team uses | Yes | The server on one machine; TLS beyond loopback ([section 6](#6-tls-for-serve)) |
| A domain wiki in a private or public cloud | Yes | A reverse proxy or tunnel with TLS in front, or built-in HTTPS; Docker is common ([section 8](#8-docker-and-host-differences)) |
| Automation (CI ingest, a bot that asks) | Yes, with an **API key** per client | Any of the above |

Plain HTTP is accepted only from the machine itself. With enforcement on, a server that would
listen beyond loopback over plain HTTP refuses to start unless you accept that on purpose
([troubleshooting](#11-troubleshooting)).

---

## 3. Roles

There are four roles, each a superset of the one before. The role name `contributor` is used
everywhere.

> The tables below are **generated from the code** (`ROLE_SCOPES` and the scope map) by
> `python scripts/sync_auth_handbook.py`, and a test fails when this file and the code disagree.
> Do not edit between the markers.

<!-- generated:roles -->
| Role | Scopes held | What it adds |
|---|---|---|
| **viewer** | `read` | ask questions, read pages, the graph and lint reports, and see their own chat sessions |
| **contributor** | `read`, `write` | Everything the role before it can do, plus: ingest sources (without `--force`; forcing needs `operate`) and follow their own ingest jobs, and read the staged pages waiting for review |
| **operator** | `read`, `write`, `operate` | Everything the role before it can do, plus: run lint, scaffold and the maintenance workflows, change page lifecycle, promote or discard staged pages, retract, export, and see, retry or delete any job |
| **admin** | `read`, `write`, `operate`, `admin` | Everything the role before it can do, plus: read the audit log and costs, change the staging policy and routing, schedule jobs from chat, see every wiki's state, and stop the server |
<!-- /generated:roles -->

Anything not listed in the scope map is refused to every role, so a feature added later stays
closed until someone decides who may use it.

<!-- generated:scopes -->
| Scope | Held by | HTTP routes | MCP tools | Chat actions | Workflows |
|---|---|---|---|---|---|
| `read` | viewer, contributor, operator, admin | 30 | 7 | 4 | 0 |
| `write` | contributor, operator, admin | 5 | 1 | 1 | 0 |
| `operate` | operator, admin | 19 | 4 | 8 | 9 |
| `admin` | admin | 19 | 0 | 1 | 0 |

<details><summary><code>read</code> in full</summary>

**HTTP routes:** `GET /`, `GET /auth/me`, `GET /config`, `GET /cross-wiki/query/stream`, `GET /epoch`, `GET /graph`, `GET /hints`, `GET /jobs`, `GET /jobs/{job_id}`, `GET /lifecycle/drafts`, `GET /lifecycle/events`, `GET /lifecycle/pages`, `GET /lifecycle/status`, `GET /lint/report`, `GET /mcp/sse`, `GET /provenance/citations`, `GET /query`, `GET /query/stream`, `GET /sessions`, `GET /sessions/{session_id}/messages`, `GET /snapshots`, `GET /status`, `POST /auth/logout`, `POST /auth/password`, `POST /context/build`, `POST /cross-wiki/query`, `POST /mcp/messages/`, `POST /query`, `POST /retrieve`, `POST /sessions`

**MCP tools:** `synthadoc_context`, `synthadoc_jobs`, `synthadoc_lint_report`, `synthadoc_list_pages`, `synthadoc_read_page`, `synthadoc_search`, `synthadoc_status`

**Chat actions:** `job_list`, `job_status`, `lint_report`, `wiki_status`

</details>

<details><summary><code>write</code> in full</summary>

**HTTP routes:** `GET /candidates`, `GET /candidates/{slug}`, `POST /analyse`, `POST /ingest`, `POST /jobs/ingest`

**MCP tools:** `synthadoc_ingest`

**Chat actions:** `ingest`

</details>

<details><summary><code>operate</code> in full</summary>

**HTTP routes:** `DELETE /jobs/{job_id}`, `GET /audit/citations/faithfulness/cache`, `GET /pages/{slug}/history`, `POST /action/confirm`, `POST /action/confirm-scoped`, `POST /audit/citations/faithfulness`, `POST /candidates/discard-all`, `POST /candidates/promote-all`, `POST /candidates/{slug}/discard`, `POST /candidates/{slug}/promote`, `POST /export`, `POST /jobs/cancel-pending`, `POST /jobs/lint`, `POST /jobs/scaffold`, `POST /jobs/{job_id}/retry`, `POST /lifecycle/transition`, `POST /pages/{slug}/rollback`, `POST /pages/{slug}/snapshot`, `POST /retract/apply`

**MCP tools:** `synthadoc_export`, `synthadoc_lifecycle`, `synthadoc_lint`, `synthadoc_write_page`

**Chat actions:** `lifecycle_activate`, `lifecycle_archive`, `lifecycle_restore`, `lint`, `orchestrate`, `scaffold`, `schedule_history`, `schedule_list`

**Workflows:** `block-apply`, `broken-citation-resolver`, `broken-wikilinks`, `content-health`, `contradiction-resolver`, `ingest-lint`, `lint-report`, `orphan-resolver`, `scaffold`

</details>

<details><summary><code>admin</code> in full</summary>

**HTTP routes:** `DELETE /jobs`, `DELETE /pages/{slug}/history`, `GET /audit/costs`, `GET /audit/events`, `GET /audit/history`, `GET /audit/queries`, `GET /docs`, `GET /docs/oauth2-redirect`, `GET /openapi.json`, `GET /redoc`, `GET /registry`, `GET /routing/status`, `GET /staging/policy`, `POST /lifecycle/events/purge`, `POST /routing/clean`, `POST /routing/init`, `POST /routing/validate`, `POST /shutdown`, `POST /staging/policy`

**Chat actions:** `schedule_add`

</details>
<!-- /generated:scopes -->

A few consequences worth knowing:

- Only **operators and admins** see other people's jobs. Everyone else sees their own.
- **Contributors** can ingest and can *read* staged pages waiting for review, but deciding on
  them (promote or discard) needs `operate`.
- **`--force` needs `operate`.** Forcing an ingest skips the duplicate check and publishes
  directly instead of staging, so it takes the same scope as promoting a staged page. A
  contributor who sends `force` gets `403`; in chat the request is refused the same way. Ingesting without `force`
  works as before, and a contributor's changes are still staged when the policy says so.
- **A contributor can `refresh` a changed URL.** A refresh never publishes: the new version waits
  for review whatever the staging policy.
- **Editing a page over MCP needs `operate`.** `synthadoc_write_page` writes an existing
  page's text directly, without staging, so it takes `operate` like `--force` does.
  A contributor key can still ingest over MCP (`synthadoc_ingest`), and what it adds is staged
  when the policy says so.
- Chat is held to the same table: asking the chat to run lint as a viewer is refused the same way
  `POST /jobs/lint` is.
- A **key** can carry any subset of scopes (`--scopes read,write`). A **user** always has a role.

---

## 4. Admin setup, in order

Do these on the machine that runs the server, as the user that runs it. In Docker, run every
`synthadoc` command with `docker exec -it <container> synthadoc …` (the `-t` lets the password
prompt hide what you type; section 8 has the rest).

**1. Install or choose the wiki, and set the model provider.**

```bash
synthadoc install history-of-computing --target ~/wikis --demo
# for your own domain: synthadoc install <name> --target ~/wikis --template <category/template>
```

The wiki asks a model to read and write, so it needs a provider and that provider's key. Set both
now: it is easier to see whether the model works while nothing requires sign-in.

*Choose the provider* in the wiki's own `history-of-computing/.synthadoc/config.toml`. Under
`[agents]` keep exactly one `default` line active; a new wiki uses Gemini and lists the others as
commented examples:

```toml
[agents]
default = { provider = "anthropic", model = "claude-haiku-5-5" }
```

*Give the server that provider's key* in the environment of the process that runs it, never in
`config.toml`:

```bash
export ANTHROPIC_API_KEY=sk-ant-…     # macOS / Linux; add it to ~/.bashrc or ~/.zshrc to keep it
set ANTHROPIC_API_KEY=sk-ant-…        # Windows cmd, current session only
```

The variable is `GEMINI_API_KEY`, `OPENAI_API_KEY`, `DEEPSEEK_API_KEY` and so on, one per provider;
Ollama and the coding-tool providers (`claude-code`, `opencode`) need no key. In Docker, pass the
keys with `--env-file` ([section 8](#8-docker-and-host-differences)). Restart the server after
either change. The full provider list, model names and free tiers are in the
[quick start, Appendix C](user-quick-start-guide.md#appendix-c--switching-llm-providers).

**2. Build a baseline.** Ingest what you want, then lint, so there is something worth protecting
and a known-good state to compare with.

```bash
synthadoc serve -w history-of-computing        # in one terminal
synthadoc ingest <source> -w history-of-computing
synthadoc lint run -w history-of-computing
```

**3. Decide staging and routing.** Who reviews new pages, and which questions go where. Both need
`admin` once enforcement is on, so settle them now.

```bash
synthadoc staging policy threshold --min-confidence medium -w history-of-computing   # low-confidence pages wait for an operator
synthadoc routing init -w history-of-computing                                       # groups pages into topic branches
```

*Staging* decides which new pages wait in `wiki/candidates/` for an operator to promote or discard.
`all` holds every new page, `threshold` holds those below a confidence, `off` publishes at once (a
template install starts at `all`, a plain install or demo at `off`, and the **Review** tab stays
empty until pages are held). The options and the review steps are in the
[quick start, Step 18](user-quick-start-guide.md#step-18--configure-candidates-staging). *Routing* narrows each question to the
most relevant branch of the wiki, at the cost of one small extra model call per question; it is a
`ROUTING.md` file, and it exists once you create it. How to build and tune it is in the
[quick start, Step 17](user-quick-start-guide.md#step-17--set-up-routingmd--scoped-search).

**4. If you use cross-wiki,** decide it now ([section 7](#7-cross-wiki)): which wikis may read which, and
whether any wiki is `sensitive`.

**5. Create the first admin.** The password is asked for twice and never appears in the command
line or shell history.

```bash
synthadoc user add --name dan --role admin -w history-of-computing
```

```
Created user 'dan' (d74d086546e1) with role: admin
```

For a script, pipe it in with `--password-stdin` (`printf '%s\n' "$PW" | synthadoc user add …`).
A password is 12 to 128 characters, not a common one, and does not contain the user name; a passphrase of several words is easiest
(`[auth] password_rules = "complexity"` also asks for upper, lower, digit and symbol).

**6. Turn enforcement on.** Order matters: **stop the server first, then edit the file, then
start it.** While enforcement is still off, `synthadoc stop` needs no credential.

```bash
synthadoc stop -w history-of-computing
```

In the wiki's `.synthadoc/config.toml`, change `enforce` under `[auth]` from `false` to `true`:

```toml
[auth]
enforce = true
```

A wiki installed before 1.6.0 has no `[auth]` section: add the two lines above to the file. A
second `[auth]` heading in the same file is an error, so check first.

```bash
synthadoc serve -w history-of-computing
```

If you edit the file while the server is still running, the server carries on with enforcement
off (it reads the setting at start), but the CLI reads the file at once, expects a key it does not
have yet, and refuses: `synthadoc stop` answers *this wiki requires a key and the CLI has no key to
send*. Stop that server with Ctrl+C in its terminal (or stop the container), then start it again.

The first start with enforcement on creates the local admin key. A server run in the foreground says so (with `--background` the message is not shown; the key is created all the same):

```
Authentication is ON for this wiki …
Notice: local admin key created at …/home/auth/<wiki id>/admin-key
```

Do not enforce before you have created a user: with no user and no key, every request is refused
until you add one.

**7. Sign in.** Open the web UI (`synthadoc web`) and sign in as `dan`.

**8. Create the other users, with temporary passwords.**

```bash
synthadoc user add --name ann --role viewer      --temporary -w history-of-computing
synthadoc user add --name bob --role contributor --temporary -w history-of-computing
synthadoc user add --name cara --role operator   --temporary -w history-of-computing
synthadoc user list -w history-of-computing
```

```
USER ID      NAME   ROLE         STATUS    PASSWORD   CREATED
d74d086546e1 dan    admin        active    set        2026-12-19 18:35 UTC-05:00
fd1b8b6b49ae ann    viewer       active    temporary  2026-12-19 18:35 UTC-05:00
```

A `temporary` password must be replaced the first time the user signs in; until then their
session can reach only the change-password screen.

**9. Hand the credentials over out of band.** Never by the channel the wiki is discussed in: a
password manager share, or a phone call. For a script or client, make an API key instead:

```bash
synthadoc key create --name ci-ingest --role contributor --expires 90d -w history-of-computing
```

```
Created key 'ci-ingest' (76c98b73c6d7) with scopes: read, write
Expires: …

  sd_76c98b73c6d7_<64 hex characters>

Store it now. It cannot be shown again; to replace it, create a new key and revoke this one.
```

Give each client its own key, set an expiry, and give it only the role it needs.

### Verify, role by role

Run these once; they take a few minutes and prove that each role gets exactly what the table says.
Replace the host and key with yours. Every line shows the answer to expect.

```bash
# No credential: refused
curl -s -w ' [%{http_code}]\n' http://127.0.0.1:7070/status
#   {"detail": "Authentication required"} [401]

# A contributor key: may read status, may not read the audit log or run lint
KEY=$(synthadoc key create --name probe --role contributor --quiet -w history-of-computing)
curl -s -w ' [%{http_code}]\n' -H "Authorization: Bearer $KEY" http://127.0.0.1:7070/status
#   {"wiki":"history-of-computing","pages":11, … } [200]
curl -s -w ' [%{http_code}]\n' -H "Authorization: Bearer $KEY" http://127.0.0.1:7070/audit/history
#   {"detail": "Not permitted"} [403]
curl -s -w ' [%{http_code}]\n' -X POST -H "Authorization: Bearer $KEY" \
     -H 'Content-Type: application/json' -d '{}' http://127.0.0.1:7070/jobs/lint
#   {"detail": "Not permitted"} [403]

# Remove the probe key
synthadoc key revoke probe -w history-of-computing
#   Revoked: 'probe' (…)
```

In the web UI, sign in as each role and compare it with the table. The console is a chat box plus
Chat, Graph and (for roles that may ingest) Review tabs; it has no separate ingest or lint
buttons. A viewer sees the chat and the graph only; a contributor and above also see Review. Ingest,
lint and the like are asked for in the chat (or run from the CLI), and the server checks every
request against the table whatever the console shows.

---

## 5. Each role's first day

![The sign-in screen](png/auth/01-sign-in.png)

**Viewer.** Sign in with the temporary password you were given. The page asks for a new password:
choose a passphrase of at least 12 characters.

![Choosing a new password after a temporary one](png/auth/02-temporary-password.png)

Then explore: ask questions in the chat, open pages,
look at the graph. A viewer cannot add or change anything; asking the chat to do so is refused
with a message that says why. The account menu (top right) changes the password and signs out.

![A viewer's console](png/auth/03-viewer.png)

![The account menu](png/auth/04-account-menu.png)

**Contributor.** Everything a viewer does, plus **ingest**: add a file, a URL or a search from the
chat (for example, ask it to ingest a URL) or with `synthadoc ingest`. New pages may be *staged* for review instead of going straight in
(the admin's staging policy decides). A contributor cannot force an ingest (`--force`, which needs `operate`), so a
re-ingest of a source that already built a page is something an operator does. To update a URL that
changed, a contributor uses `--refresh`, and the new version waits for review. A contributor can open the Review view and *read* what is
waiting. Promote and Discard need `operate`. The console still shows both buttons, so a
contributor can see who decides; pressing one only shows "Only an operator or admin can promote or
discard. Ask one of them." and sends nothing. (Through the API the server answers
`403 Not permitted`.)

![Review, as a contributor](png/auth/05-contributor-review.png)

**Operator.** Everything a contributor does, plus the upkeep: **promote or discard** staged pages;
run **lint** and the maintenance **workflows** (each shows a diff and waits for confirmation);
change page lifecycle (activate, archive, restore, roll back); export; retract sensitive text; see
and manage every job. A promoted page stays a *draft* until lint publishes it, and drafts are left
out of answers, so after promoting, run lint.

![Review, as an operator](png/auth/06-operator-review.png)

**Admin.** Everything above, plus the audit log and costs, staging policy and routing, scheduling
from chat, and stopping the server. The audit log is read with `synthadoc audit events` (or the
REST API), not in the web console. Admins also use the CLI on the server's machine
([section 9](#9-operating-it)).

![The console, signed in as an admin](png/auth/07-admin.png)

These images are made by `python scripts/auth_screens.py` from a throwaway demo wiki, so they can
be retaken after a UI change.


---

## 6. TLS for `serve`

Sign-in sends a password and a session cookie, so beyond your own machine it must travel over
HTTPS. There are five ways to get it, listed from the easiest to the hardest. **Do one of them, not
several.** Start at the top: move down the list only when an option does not fit.

| | Choose this | When |
|---|---|---|
| 1 | **[a. Self-signed](#a-self-signed)** | You want HTTPS working now, on one machine or for a small team whose machines you can set up |
| 2 | **[b. Built-in HTTPS](#b-built-in-https)** | You already have a certificate and key your clients trust (including in Docker) |
| 3 | **[c. An internal CA or `mkcert`](#c-an-internal-ca-or-mkcert)** | A private intranet where you can make a certificate your machines trust |
| 4 | **[d. Cloudflare Tunnel](#d-cloudflare-tunnel)** | Public or cloud, you own a domain, and you want no open port |
| 5 | **[e. Caddy or nginx](#e-caddy-and-nginx)** | A server with a public name and ports 80 and 443 open, or one that already runs a proxy |

Options a and b make Synthadoc serve HTTPS itself: you give it a certificate and key, and there is
no proxy. Options d and e put a **proxy** in front of it, which holds the certificate and passes
requests to Synthadoc on the same machine. Option c is about getting a certificate; you then use it
with b or e.

Whichever you choose, finish with [Check your setup](#check-your-setup) at the end of this section:
it confirms that sign-in works over HTTPS and shows what the server recorded. With Synthadoc's own
HTTPS (a, b) the server also refuses to start unless the certificate and key are usable, so a running
server is a good sign. With b the browser shows a padlock; with a it warns, as it always does for a
self-signed certificate.

### a. Self-signed

The shortest route: nothing to buy and no other software. A self-signed certificate is not signed
by a CA anyone knows, so every browser warns until you give each machine the certificate to trust
(import `cert.pem` into the browser or the machine's trust store). That is fine for a lab, or for a
small internal team whose machines you can set up. For many users, or people you cannot reach, use a
later option. Do these steps in order, with the server stopped.

**1. Make a certificate and a key** (needs `openssl`; Git for Windows includes one), in a folder
only you can read. When it succeeds, the one `openssl` command writes **both files**: `key.pem`,
the private key (`-keyout`), and `cert.pem`, the certificate (`-out`):

```bash
mkdir -p ~/wikis/tls && cd ~/wikis/tls
MSYS_NO_PATHCONV=1 openssl req -x509 -newkey rsa:2048 -nodes -days 365 -keyout key.pem -out cert.pem \
  -subj "/CN=localhost" -addext "subjectAltName=DNS:localhost,IP:127.0.0.1"
chmod 600 key.pem
ls                          # must show both cert.pem and key.pem
```

The `MSYS_NO_PATHCONV=1` at the start is for Git Bash on Windows, which otherwise rewrites
`/CN=localhost` into a Windows path (`C:/Program Files/Git/CN=localhost`); `openssl` then fails
after writing only `key.pem`. It does no harm on Linux or macOS. If `ls` shows only `key.pem`,
delete it and run the command again.

To reach the wiki by another name or address, add it to `subjectAltName`, for example
`DNS:localhost,IP:127.0.0.1,DNS:wiki.lab,IP:192.168.1.20`.

**2. Point the wiki at them,** in `history-of-computing/.synthadoc/config.toml`. Both paths are
absolute, and `enforce` must be on. A new wiki's file already has `tls_cert = ""` and `tls_key = ""`
under `[server]`: **fill those two lines in**, because a second line with the same key stops the
server with `ERR-CFG-003`:

```toml
[server]
tls_cert = "/home/<you>/wikis/tls/cert.pem"
tls_key  = "/home/<you>/wikis/tls/key.pem"
# host = "0.0.0.0"          # only if other machines must connect to it

[auth]
enforce = true
```

**On Windows,** a backslash starts an escape in a double-quoted TOML string, so `"C:\Users\<you>\wikis\tls\cert.pem"`
with single backslashes is an error. Write the path in any one of these forms:

```toml
tls_cert = "C:\\Users\\<you>\\wikis\\tls\\cert.pem"     # doubled backslashes
tls_cert = 'C:\Users\<you>\wikis\tls\cert.pem'            # single quotes: no escaping
tls_cert = "C:/Users/<you>/wikis/tls/cert.pem"              # forward slashes
```

**3. Start the server and check it:**

```bash
synthadoc serve -w history-of-computing
curl --cacert ~/wikis/tls/cert.pem https://localhost:7070/health
```

The `curl` answer means HTTPS works. In a browser, open `https://localhost:7070/app` and accept the
warning (or import `cert.pem` to remove it). The server's own machine (the CLI, `status`, `stop`)
keeps working. Then sign in and follow [Check your setup](#check-your-setup).

**Know the limit.** The Synthadoc CLI is a tool for the server's own machine: it always talks to
`127.0.0.1`, and it has no option for another server's address. People on other machines use the web
UI, and programs (scripts, CI, MCP clients) call the HTTPS address with an API key; each of those has
to trust `cert.pem` itself, or you choose b, d or e with a publicly trusted certificate. The server's rules about the key file, TLS versions and renewal are the ones listed under
[b](#b-built-in-https).

### b. Built-in HTTPS

For a server that has a certificate its clients already trust and no proxy in front of it
(typically one name, one machine, or a container). Do these steps in order.

**1. Get a certificate and its private key** (from your CA, from Let's Encrypt, or by following
[c](#c-an-internal-ca-or-mkcert)), as two files: the
certificate, often `fullchain.pem`, which goes in `tls_cert`, and the private key, often
`privkey.pem`, which goes in `tls_key`. Then check three things:

- **Absolute paths** in both settings (on Windows see the note in [a](#a-self-signed), step 2, about backslashes).
- **No passphrase on the key.** The server cannot ask for one, and refuses an encrypted key.
- **The key is private to the account that runs the server.** Own it as that user and restrict it:
  `chmod 600 /etc/ssl/wiki/privkey.pem` (or `640` if a group that account belongs to needs to read
  it). The server refuses to start if any other user of the machine can read or write the key. The
  certificate is public and can stay readable by everyone (`644`).

Certbot keeps `privkey.pem` readable by root only. If the server runs as another user, copy the two
files somewhere that user owns and set the permissions above, and copy them again after each
renewal.

**2. Point the wiki at them,** in `history-of-computing/.synthadoc/config.toml` (fill in the existing `tls_cert` and `tls_key` lines under `[server]`; do not add a second pair):

```toml
[server]
tls_cert = "/etc/ssl/wiki/fullchain.pem"     # a chain file is fine
tls_key  = "/etc/ssl/wiki/privkey.pem"
host     = "0.0.0.0"                          # now safe to listen beyond loopback

[auth]
enforce = true                                # required
```

**3. Restart the server and check it.** `synthadoc serve -w history-of-computing` refuses to start
(`ERR-CFG-007`, with the fix) if anything is wrong, so a running server is a good sign. Then open
`https://<your name>:7070/app`: the browser should show a padlock. Then sign in and follow
[Check your setup](#check-your-setup).

What to know:

- **Both paths are absolute**, set together, and the key has no passphrase.
- **TLS 1.2 or later**, and for 1.2 only ECDHE suites with AES-GCM or ChaCha20-Poly1305. The port
  speaks only HTTPS: a plain `http://` request to it gets no answer.
- **The server refuses to start** (`ERR-CFG-007`, with the fix) when only one of the two is set,
  when `enforce` is off, when a file is missing or unreadable, when the key has a passphrase, when
  the pair does not match, or when the key is readable or writable by every user of the machine.
  Group access is allowed (Debian's `ssl-cert` group). A Docker or Compose secret under
  `/run/secrets`, and a Kubernetes secret under `/var/run/secrets`, are accepted as they are mounted;
  for a Kubernetes volume elsewhere, set `defaultMode: 0440`, since a read-only volume cannot be
  changed with `chmod`.
- **The admin listener stays plain HTTP on loopback.** The CLI, `status`, `stop`, the Obsidian
  plugin and cross-wiki calls on the same machine keep working with no extra setup: they reach the
  public port at `https://127.0.0.1`, without a name check, because the certificate names the
  public address and not `127.0.0.1`. On a machine shared with other accounts, run these commands
  only while the server is up: while it is stopped another account could open its port and
  receive the key the CLI sends.
- **Windows.** The key file's permissions are not checked on Windows: keep it in a folder only the
  server's account can read.
- **Renewal.** The certificate is read when the server starts: **restart after each renewal.** The
  server warns at start-up, and once a day, when the certificate has 14 days or fewer left.
- **Edit TLS settings with the server stopped.** Commands that look at several wikis (`status
  --all`, `serve --all`) take the scheme from the config file, so editing it while the server runs
  makes them look for the old one.
- **`synthadoc web`** does not open a browser, because the certificate does not name `127.0.0.1` and
  the browser would warn about the name. It prints the form to use: open the name on the
  certificate yourself, for example `https://localhost:7080/app` for a self-signed lab certificate,
  or `https://wiki.example.com/app` for a real name.

**Docker.** Put the certificate and key where the container can read them (a volume the key is
copied into, or Compose secrets: on Docker Desktop for Windows or macOS a key mounted straight from
the host looks readable by everyone and is refused) and publish the port on the address your
clients use; `allow_plain_http` is not needed. The image's health check follows `tls_cert`. The
steps, with the commands, are in the Docker guide:
[Step 6, share it with a team](docker-deploy.md#step-6--share-it-with-a-team-sign-in-and-https-optional).

Why not a proxy inside a container? A proxy in another container connects from the container
network, not from loopback, so Synthadoc ignores its `X-Forwarded-Proto` and refuses sign-in unless
you set `allow_plain_http` (and then the cookie is not marked `Secure`). Built-in HTTPS, or a proxy
on the host, avoids that.

### c. An internal CA or `mkcert`

Browsers trust a certificate only when a CA they know signed it, and no one can remove a browser's
self-signed warning from the server's side. Do these steps in order.

**1. Get a certificate for the wiki's name that your machines trust.** Pick one:

- **An internal CA.** Your organization's CA signs a certificate for the wiki's name; its root is
  already (or is installed) on every machine. For a small team, [`mkcert`](https://github.com/FiloSottile/mkcert)
  makes a local CA and installs its root on the machines you run it on.
- **Let's Encrypt with the DNS challenge.** Works for a name that is not reachable from the
  internet: you prove you own the domain through a DNS record. Use any ACME client that supports
  your DNS provider.
- **`tailscale serve`.** For a tailnet, it serves the wiki at `https://<machine>.<tailnet>.ts.net`
  with a real certificate, so for this one skip step 2. Whether it sends the forwarding headers
  depends on the version; run [Check your setup](#check-your-setup).

**2. Put that certificate to use.** Choose one, and note where the certificate and key go:

- **With a proxy: follow (e).** The certificate and key go in the *proxy's* configuration, not in
  Synthadoc's `config.toml`. In nginx set `ssl_certificate` and `ssl_certificate_key` to your
  files. In Caddy add `tls /path/to/cert.pem /path/to/key.pem` inside the site block (this replaces
  the automatic Let's Encrypt certificate). In `config.toml` you set only `allowed_hosts` (step 1
  of (e)) and leave `tls_cert` and `tls_key` empty.
- **Without a proxy: follow (b).** The certificate and key go in Synthadoc's `config.toml`, as
  `tls_cert` and `tls_key` (step 2 of (b)).

**3. Check it** with [Check your setup](#check-your-setup).

### How a proxy is trusted (options d and e)

**What the server needs to see.** Synthadoc never terminates anyone else's TLS; it trusts a
proxy only when **all** of these hold, and ignores the proxy's headers otherwise:

- the proxy runs **on the same machine** and connects over loopback (`127.0.0.1` or `::1`);
- the request's `Host` is a name you listed in `[server] allowed_hosts`;
- the proxy sends `X-Forwarded-Proto: https` (so sign-in is accepted and the cookie is `Secure`)
  and `X-Forwarded-For` (the **last** entry is taken as the client's address, which the sign-in
  limit counts; it must be the real visitor, so the proxy must append, not pass along a header the
  client wrote).

```toml
[server]
allowed_hosts = ["wiki.example.com"]     # every name the proxy serves the wiki under
```

Keep `host = "127.0.0.1"` (the default) so the plain port is not reachable except through the
proxy. A request for any other `Host` is refused (`403 Request refused: unknown host name`).

### d. Cloudflare Tunnel

Free, a real certificate, and no inbound port: `cloudflared` on the server's machine makes an
outbound connection and Cloudflare serves the public name. A permanent tunnel needs a domain on
Cloudflare; a quick test does not. Do these steps in order.

**1. Tell the wiki its public name,** in `history-of-computing/.synthadoc/config.toml`, then restart
the server. Keep `host = "127.0.0.1"` so the plain port is reachable only through the tunnel:

```toml
[server]
allowed_hosts = ["wiki.example.com"]     # the public name you will use

[auth]
enforce = true
```

**2. Run the tunnel on the same machine as the server** (not in a separate container, so it connects
over loopback).

- *Quick test:* `cloudflared tunnel --url http://127.0.0.1:7070` prints a temporary public name.
  Add that name to `allowed_hosts` and restart the server, or the wiki refuses it as an unknown host.
- *Permanent:* create a tunnel in the Cloudflare dashboard and point the public hostname at
  `http://127.0.0.1:7070`.

**3. Check it** with [Check your setup](#check-your-setup): the sign-in audit should show visitors'
addresses, not `127.0.0.1`. Cloudflare adds the visitor's address to `X-Forwarded-For` and sets
`X-Forwarded-Proto`.

Know that **Cloudflare terminates TLS and can read the traffic**, including passwords and page
content. If that is not acceptable, use (b) or (e).

### e. Caddy and nginx

For a server with a public name and ports 80 and 443 open. Use either Caddy or nginx, not both. Do
these steps in order.

**1. Tell the wiki its public name,** in `history-of-computing/.synthadoc/config.toml`, then restart
the server. Keep `host = "127.0.0.1"` so the plain port is reachable only through the proxy:

```toml
[server]
allowed_hosts = ["wiki.example.com"]     # every name the proxy serves the wiki under

[auth]
enforce = true
```

**2. Set up the proxy, on the same machine as the server.** Pick one. The certificate lives in the
proxy's configuration; Synthadoc's `tls_cert` and `tls_key` stay empty.

*Caddy* obtains and renews a Let's Encrypt certificate by itself and sets the forwarding headers.
Put this in the `Caddyfile` and reload Caddy:

```
wiki.example.com {
    reverse_proxy 127.0.0.1:7070
    header Strict-Transport-Security "max-age=31536000"
}
```

*nginx* (with a certificate from certbot or your own). Put this in a server file and reload nginx:

```nginx
server {
    listen 443 ssl;
    server_name wiki.example.com;
    ssl_certificate     /etc/letsencrypt/live/wiki.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/wiki.example.com/privkey.pem;
    add_header Strict-Transport-Security "max-age=31536000" always;

    location / {
        proxy_pass http://127.0.0.1:7070;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;   # appends the real client
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_buffering off;                                           # answers stream as they are written
    }
}
```

**3. Check it** with [Check your setup](#check-your-setup). Both configurations are the usual ones;
they were not run for this handbook, so the check matters. HSTS tells browsers to refuse plain HTTP
for the name from then on; add it once HTTPS works.

### Check your setup

The last step for every option above. Open the web UI at the address you use, sign in, then ask the
server what it recorded:

```bash
synthadoc audit events -w history-of-computing -n 5 --latest
```

(`--latest` shows the newest events; without it the list starts with the oldest, so a wiki with
more than five events would never show your sign-in.)

**For every option:**

- A `signin_ok` event for your user is the newest, or close to it. A `signin_failed` event means the
  password was wrong; no sign-in event at all means the request never reached the sign-in (see the
  `403` below).
- The browser's cookie for the site has the **Secure** flag (developer tools, Application,
  Cookies). With a proxy, if it does not, the proxy is not sending `X-Forwarded-Proto: https`.

**With Synthadoc's own HTTPS (a, b):** the event's `address` is the client's: `127.0.0.1` when the
browser is on the same machine, and the other machine's address when it is not. In Docker the
address is the one the container sees: the bridge gateway (often `172.17.0.1`) for a browser on the
Docker host.

**With a proxy (d, e, or c with a proxy):**

- The `address` is your **real address**, not `127.0.0.1`. If you see the proxy's address there, the
  proxy is not sending `X-Forwarded-For` as required above, and the sign-in limit will treat every
  visitor as one.
- `403 Sign-in needs HTTPS or a connection from this machine` means the proxy's request was not
  recognised: check the three conditions under [How a proxy is trusted](#how-a-proxy-is-trusted-options-d-and-e).

---

## 7. Cross-wiki

Cross-wiki queries let one wiki (the *coordinator*) read other wikis (the *peers*) on the **same
machine**. With enforcement on, a coordinator may read a peer only when you link them, and the link
grants exactly one thing: read-only access (`read`) to that peer, held in a key that is never shown.

```bash
synthadoc cross-wiki link   research   history-of-computing   # research may read history
synthadoc cross-wiki link   research   --all                  # every other wiki on this machine
synthadoc cross-wiki peers  research                          # who it holds a key for
synthadoc cross-wiki unlink research   history-of-computing   # revoke it
```

- **`sensitive`.** A wiki with `[auth] sensitive = true` refuses cross-wiki reads unless the
  coordinator's wiki id is in `[auth] cross_wiki_allow`. This needs enforcement: without it the
  server cannot tell who is asking.
- **Same machine only.** Peers are reached on this machine; a link sends its key only to a loopback
  address.
- **What a link grants.** A read-only key on the peer: what a viewer may do there (ask, read,
  retrieve), and nothing that writes or administers. It is made and stored by `link` and never
  shown; `unlink` revokes it.
- **Unlinked or off.** A peer that is not linked is skipped, with a warning naming the command to
  run; the web UI lists it as not linked, never as searched. A peer that is down is reported
  offline.

---

## 8. Docker and host differences

| | Host | Docker |
|---|---|---|
| Running `synthadoc` commands | In your shell | `docker exec -it <container> synthadoc …` (as the user that runs the server; see below) |
| Password prompt | Hidden by the terminal | Use `-it`. Without `-t` Docker gives the command no terminal, so what you type may be shown; that is how `docker exec` behaves, not something Synthadoc controls. In scripts use `--password-stdin` |
| Where secrets live | `~/.synthadoc` (or `$SYNTHADOC_HOME`) | The container's own filesystem unless you set `SYNTHADOC_HOME=/state` **and** mount a volume on `/state` |
| Keeping users and keys | Automatic | Without both of those, the secrets vanish with the container and enforcement **fails closed** (no one can sign in) |
| Plain HTTP beyond loopback | Refused to start | Inside a container the server listens on `0.0.0.0`; accept that deliberately with `SYNTHADOC_ALLOW_PLAIN_HTTP=1` and publish only `127.0.0.1:<port>:<port>`, or serve HTTPS ([Docker guide](docker-deploy.md#f-security)) |
| The admin listener | Loopback port (server port + 10000 by default) | Publish it to `127.0.0.1` only, or leave it unpublished and use `docker exec` |
| The local admin key file | Owned by you | Owned by the user the container runs as: uid 1000 by default, or the `--user` you gave `docker run` |
| Running as another user | n/a | `docker exec` with no `--user` runs as the user the container was started with, which is right. Naming a different one, such as root, fails the owner check on the secret folder, by design; the error names both users. Under rootless Docker the container runs as root inside (`--user 0:0`), so `docker exec --user 0` is correct there. When you do name one, give both ids: `--user $(id -u):$(id -g)` |

Example (details in the [Docker guide](docker-deploy.md); for HTTPS, follow its
[Step 6](docker-deploy.md#step-6--share-it-with-a-team-sign-in-and-https-optional)):

```bash
docker run -d --name history-of-computing \
  -p 127.0.0.1:7070:7070 \
  -v ~/wikis/history-of-computing:/wiki \
  -v synthadoc-state:/state -e SYNTHADOC_HOME=/state \
  -e SYNTHADOC_ALLOW_PLAIN_HTTP=1 --env-file ~/wikis/.env \
  chenp/synthadoc:latest

docker exec -it history-of-computing synthadoc user add --name dan --role admin
```

**Backups.** `synthadoc backup` zips the wiki folder only. Back up the `SYNTHADOC_HOME` volume
separately and deliberately; it holds the users and keys.

---

## 9. Operating it

The CLI is for the server's own machine, where it needs nothing more than the local admin key (it
acts as an admin). It is not a role boundary: it also reads and changes the wiki's files and
processes directly (`user`, `key`, `audit`, `stop`), so treat access to the server's machine as
administrator access. It is not a remote client either: other machines use the web UI, and
programs call the server's HTTPS address with an API key. If a command stops with `ERR-SRV-006`,
run it on the server's machine as the account that runs the server.

### Users

```bash
synthadoc user list            [--all]            # --all includes disabled users
synthadoc user role   ann contributor             # change a role
synthadoc user disable ann                        # stops sign-in and ends their sessions; history kept
synthadoc user enable  ann                        # back, same id and history
synthadoc user passwd  ann [--temporary]          # set a password (also how a lost password is recovered)
```

A user's history belongs to their id, not their name, so disabling and re-enabling loses nothing.

**A lost admin password** is recovered on the machine that runs the server, with
`synthadoc user passwd <name> --temporary`: the CLI there uses the local admin key and is never
slowed down by the sign-in limits. **Nobody can recover it remotely, by design.** If every admin
is disabled or gone, run `synthadoc user add --name <new> --role admin` on the host.

### API keys

```bash
synthadoc key create --name ci-ingest --role contributor --expires 90d   # shown once
synthadoc key list   [--all]                       # --all adds revoked and expired keys
synthadoc key revoke ci-ingest                     # by name or id; stops on the next request
```

- **Expiry.** `--expires 30d`, `12h` or a date (`2027-03-01`, valid through that day). The server
  logs a warning when a key has 14 days or fewer left, and `key list` shows `EXPIRES` and
  `LAST USED`.
- **Rotation.** Make the new key, switch the client, check `LAST USED` moved, then revoke the old
  one. There is no overlap problem: both work until you revoke.
- **One key per client.** Then revoking one client never breaks another, and `LAST USED` tells you
  which are still alive.

### Sign-in limits (the `429` answer)

Repeated failures slow sign-in down; they never lock an account, so nobody can lock the real user
out by failing as them. Each (user, address) pair waits `1, 2, 4 … 60` seconds after its 1st, 2nd,
3rd … failure, and an address starts waiting after 10 failures. The answer is `429 Too many
attempts; try again later` with a `Retry-After` header. Counters are in memory and reset after 15
minutes without a failure or a restart. A session ends after 12 hours without a request or 7 days
in all, and at once when the user is disabled or the password changes.

### The audit log

Sign-ins, failures, user and key changes and job decisions are written to `audit.db`:

```bash
synthadoc audit events -w history-of-computing -n 20 --latest   # needs the admin role or the local admin key
```

```
2026-12-19 18:35   signin_ok       user:fd1b8b6b…   {"address": "127.0.0.1"}
2026-12-19 18:35   signin_failed                    {"name": "ann", "address": "127.0.0.1"}
```

A password, a key or a session token never appears in it.

### Scheduled jobs

Entries in `schedules.json` are signed so that a file edited by hand, synced from elsewhere or
restored from a backup does not run unattended. Entries made before you turned enforcement on are
**skipped until you confirm them**:

```bash
synthadoc schedule list    -w history-of-computing
synthadoc schedule confirm -w history-of-computing          # every entry, after reviewing them
synthadoc schedule confirm <ID> -w history-of-computing     # one entry
```

A scheduled run uses the scopes of whoever created the entry, as they were when it was made.

### Backup, restore and moving a wiki

Back up **two things**: the wiki folder (`synthadoc backup`) and the secret home
(`$SYNTHADOC_HOME`, or `~/.synthadoc`). Restoring only the folder gives a wiki with no users or
keys. After you **move, rename or restore** a wiki folder, reattach its secrets:

```bash
synthadoc wiki rebind -w <wiki>
synthadoc wiki rebind --wiki-id <id> -w <wiki>     # for a folder restored without .synthadoc/wiki_id
```

### Rolling back

To go back to no sign-in: set `enforce = false` (or remove the line) and restart. Users and keys are
kept, so turning it on again needs no re-setup. While it is off, anyone who can reach the port can
use the wiki again, so roll back only on a server nobody else can reach.

---

## 10. Upgrading from 1.5.x

- Existing wikis **stay off**. Upgrading changes nothing about who can reach them.
- To turn it on, follow [section 4](#4-admin-setup-in-order); the first admin and `enforce = true`
  are the only required steps.
- **Older chat sessions** have no owner. Once enforcement is on, they are visible to admins only.
  Say so to the people who used them. The same goes for jobs queued before enforcement: only
  operators and admins can see them.
- **Scheduled entries** made before the upgrade are skipped until `synthadoc schedule confirm`.
- **The Obsidian plugin** is for the person who runs the server, on the server's machine. Once
  enforcement is on, `synthadoc serve` fills in its two settings (a **Key file** holding the local
  admin key, and the admin URL) for the wiki's own vault, so there is nothing to configure. Teammates
  use the web UI.

---

## 11. Troubleshooting

| You see | It means | Do |
|---|---|---|
| `401 Authentication required` | No credential, or an expired, revoked or wrong one | Sign in, or send `Authorization: Bearer <key>`; `key list --all` shows whether it expired or was revoked |
| `403 Not permitted` | The credential is fine but its role lacks the scope | Compare with the [table](#3-roles); use a key or user with the right role |
| `429 Too many attempts` | Sign-in failures from this name and address | Wait `Retry-After` seconds; it never locks the account |
| `403 Sign-in needs HTTPS or a connection from this machine` | You reached the server over plain HTTP from another machine | Use HTTPS ([section 6](#6-tls-for-serve)) or the server's own machine |
| `ERR-SRV-006` | Enforcement is on and the CLI has nothing to send | Run the CLI on the server's machine as the account that runs the server |
| The server will not start: plain HTTP | It would listen beyond loopback over plain HTTP with enforcement on | Bind to loopback behind a TLS proxy, serve HTTPS, or accept it on purpose (`allow_plain_http`; Docker) |
| A message about the secret folder's owner or permissions | The secret home is owned by someone else or readable by others | Run as the owning user; in Docker use `docker exec --user 1000` |
| `ERR-CFG-007` | The server's TLS settings (`tls_cert`, `tls_key`) cannot be used | Read the message: it names the file or setting. Both paths must be absolute and set together, `[auth] enforce` must be on, the key must have no passphrase and must not be readable or writable by every user |
| `ERR-CFG-006` | An unknown or mistyped setting under `[auth]` | Correct it; `enforce` must be a TOML boolean (`true`, not `"true"`) |
| Everyone is refused after a restart in Docker | The secret home was not on a volume | Mount a volume on `/state` **and** set `SYNTHADOC_HOME=/state`, then create the admin again |
| Locked out: no admin can sign in | Every admin is disabled, or the password is lost | On the host: `synthadoc user passwd <admin> --temporary`, or add a new admin ([section 9](#9-operating-it)) |
| A job is not in the list | A contributor sees only the jobs they submitted, and a viewer submits none | Ask an operator, or check the role |
| After moving the wiki folder, nobody can sign in | The folder no longer matches its secrets | `synthadoc wiki rebind -w <wiki>` |

---

## 12. Security notes

- **Secrets in source URLs.** A URL you ingest can carry a token (`?key=…`). Synthadoc warns when it
  sees one and masks it in the audit views, but the original is kept so the page can be
  re-fetched; backups and the audit database hold those raw URLs. Treat them as secrets.
- **Keys and passwords are never logged** or printed after creation, and a failed sign-in gives
  one answer for every cause, so an unknown name cannot be told from a wrong password.
- **The local admin key** is not an API key: the public port answers `401` to it, and the admin
  listener accepts nothing else. It never leaves the machine.
- **The plain port** must not face a network. Keep the server on loopback or behind TLS; publish
  Docker ports only on `127.0.0.1`.
- **What the threat model covers** and what it leaves out are in the
  [threat model](auth-threat-model.md); how it is built is in the
  [design](design.md#authentication-v160).
