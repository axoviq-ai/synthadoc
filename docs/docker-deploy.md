# Synthadoc Docker Deployment Guide

## Table of Contents

1. [Why Docker](#why-docker)
2. [Architecture](#architecture)
3. [Prerequisites](#prerequisites)
4. [API Key Setup](#api-key-setup)
5. [Quick Start](#quick-start)
6. [Running CLI Commands Inside the Container](#running-cli-commands-inside-the-container)
7. [Accessing the Web UI and Obsidian](#accessing-the-web-ui-and-obsidian)
8. [Configuration](#configuration)
9. [Maintenance](#maintenance)

**Appendix**

- [A. Platform-Native Runtimes](#a-platform-native-runtimes)
- [B. Docker Compose](#b-docker-compose)
- [C. CI/CD — Scheduled Ingest](#c-cicd--scheduled-ingest)
- [D. File Permissions on Linux Hosts](#d-file-permissions-on-linux-hosts)
- [E. Export, Backup, and Restore Paths](#e-export-backup-and-restore-paths)
- [F. Security](#f-security)
- [G. Local Build and Test (Windows)](#g-local-build-and-test-windows)
- [H. Troubleshooting](#h-troubleshooting)

> **Changes in v1.6.0.** Each is also marked **🆕 v1.6.0** where it appears:
>
> - [`SYNTHADOC_HOME`: keep keys and state across container recreates](#v160-synthadoc-home), and the `/state` mount point that now ships in the image.
> - [Run as any user id](#d-file-permissions-on-linux-hosts), with a message that names the folder and the fix when the wiki folder is not writable (`ERR-WIKI-003`), including rootless Docker and Podman.
> - [Health check](#health-check) that reports a wiki whose sign-in storage is unusable, and follows `tls_cert` when the server serves HTTPS.
> - [HTTPS without a proxy](#f-security) (`[server] tls_cert` and `tls_key`), and [sign-in and roles](#users-and-api-keys-sign-in-on) for a shared wiki; [Step 6](#step-6--share-it-with-a-team-sign-in-and-https-optional) puts them together for a team.
> - A [shared-host note](#who-else-on-a-shared-linux-host-can-see-the-wiki): what other accounts on a Linux host can read, and how to close it.

---

## Why Docker

`pip install synthadoc` is the recommended path for personal, single-machine use. Docker is the right choice when you need to go beyond that:

| Use case | Why Docker helps |
|---|---|
| **Team / shared server** | One wiki instance on a shared server, no per-user Python environment required. Teammates reach it through an authenticating proxy, a VPN or an SSH tunnel (see [Network access](#f-security)) |
| **CI/CD pipelines** | Reproducible runtime for scheduled ingest, lint, and lifecycle jobs in GitHub Actions, GitLab CI, or any OCI-compatible runner |
| **Windows isolation** | Avoids Python path and encoding edge cases; the container is always Linux regardless of the host OS |
| **Reproducible deployments** | Pinned image tag guarantees the same runtime version across dev, staging, and production |
| **Sidecar LLM (Ollama)** | Run Synthadoc alongside a local Ollama instance in one Compose stack — no cloud API key needed |
| **Agent sandboxing** | All agent operations — URL fetch, PDF extraction, skill subprocesses, LLM-driven file writes — run inside the container and cannot reach the host OS outside the mounted wiki folder. Teams with a policy that agent workloads must stay off the host satisfy it by default |

For personal use, `pip install synthadoc` is the simpler path — but Docker still adds value: the container is fully isolated from your OS, Python environment, and system libraries. Only the mounted wiki folder is shared with the host. If isolation and a clean sandbox matter to you (especially on Windows, where Python environment conflicts are common), Docker is a reasonable personal choice too.

> **Disk growth:** Docker does not cap bind-mount size — the wiki folder can grow until the host disk is full. For production deployments, place the wiki directory on a dedicated partition or LVM/ZFS/BTRFS volume with a quota enforced at the OS level. On Kubernetes, a `PersistentVolumeClaim` with a `storage:` limit is the clean solution. Synthadoc's `max_pages_per_ingest` and `max_source_chars` settings provide a soft guard against runaway ingest growth but do not cap total wiki size.

---

## Architecture

> The diagram and examples throughout this guide use **`history-of-computing`** as the example wiki. Substitute your own wiki name and folder wherever you see it.

```
Host machine
├── ~/wikis/history-of-computing/          ← wiki files live here (Obsidian reads these directly)
│   ├── .synthadoc/
│   │   ├── config.toml
│   │   └── synthadoc.db
│   ├── raw_sources/
│   └── pages/
│
└── Docker container (synthadoc:latest)
    ├── /wiki  →  bind-mounted from ~/wikis/history-of-computing
    ├── port 7070  →  mapped to host port 7070 (same as assigned)
    └── synthadoc serve -w /wiki --host 0.0.0.0
```

**Design decisions:**

- **One wiki per container** — matches the one-process/one-port model; run multiple containers on different host ports for multiple wikis
- **Wiki files on the host** — the container mounts the wiki as a volume, so Obsidian and other tools access the files normally without going through the container
- **No registry inside the container** — the server always starts with an explicit `-w /wiki` path; the synthadoc registry is not used
- **Port matches the installed wiki** — the container reads the port from the wiki's `config.toml` (set by `synthadoc install`). Map it symmetrically, on this machine only: `-p 127.0.0.1:7070:7070` for a wiki assigned 7070, `-p 127.0.0.1:7071:7071` for one assigned 7071 (see [Network access](#f-security)). Obsidian and other tools need no reconfiguration when switching between Docker and native `synthadoc serve`.
- **API keys via environment variables only** — never baked into the image
- **Non-root user** — the container runs as uid 1000 (`synthadoc`) for standard container hardening

---

## Prerequisites

| Platform | Runtime | Requirement |
|---|---|---|
| **Linux** | Docker Engine | Standard `docker` install — [docs.docker.com/engine/install](https://docs.docker.com/engine/install/) |
| **Linux** | Docker Compose | Required for multi-wiki and CI/CD setups — [docs.docker.com/compose/install/linux](https://docs.docker.com/compose/install/linux/) |
| **macOS (Apple Silicon)** | Apple `container` (built-in) | macOS 26 (Tahoe)+, M1 or later — no install needed |
| **macOS (Apple Silicon)** | Docker Desktop | Alternative if macOS < 26; includes Compose — [docs.docker.com/desktop/install/mac-install](https://docs.docker.com/desktop/install/mac-install/) |
| **macOS (Intel)** | Docker Desktop | Required — Apple's `container` tool does not support Intel. Affects Mac Pro 2019, MacBook Air/Pro pre-2020, iMac pre-2021; includes Compose — [docs.docker.com/desktop/install/mac-install](https://docs.docker.com/desktop/install/mac-install/) |
| **Windows** | WSL Containers (`wslc`) | Windows 11, WSL 2.9.3+ — no install needed |
| **Windows** | Docker Desktop | Alternative, or required for Docker Compose; includes Compose — [docs.docker.com/desktop/install/windows-install](https://docs.docker.com/desktop/install/windows-install/) |

All runtimes use the same OCI image — no separate image per platform.

**No Python needed on the host.** Every `synthadoc` command in this guide, including creating a wiki, runs inside a container. Besides a container runtime you only need a text editor (to set the LLM provider in `config.toml`) and, optionally, Obsidian.

**How commands are shown.** Each section shows **Windows** commands first, then **Linux / macOS**. Notes on Windows differences:

- `~` is not expanded inside `docker -v` paths — Windows commands use `"%USERPROFILE%\wikis\…"` instead.
- Long commands use backslash (`\`) continuation on Linux / macOS. Windows commands are single-line so they paste directly into `cmd.exe` without issues.
- `docker exec …` commands work identically on every platform and are shown once.

---

## API Key Setup

Create a `.env` file in your wikis folder, `~/wikis/.env`, outside any wiki folder. Never commit it to git. It holds the API key for the LLM provider you will select in the wiki's `config.toml` (Step 3), plus optional extras. For example, to use MiniMax:

```bash
# ~/wikis/.env

# LLM provider — exactly one required; it must match the provider selected in config.toml
MINIMAX_API_KEY=sk-...
# ANTHROPIC_API_KEY=sk-ant-...
# OPENAI_API_KEY=sk-...
# GEMINI_API_KEY=AI...
# GROQ_API_KEY=gsk_...
# DEEPSEEK_API_KEY=sk-...

# Web search — optional, enables "search for:" ingest jobs
TAVILY_API_KEY=tvly-...
```

On Windows, create it with `notepad "%USERPROFILE%\wikis\.env"` (after `~/wikis` exists, Step 2) and save it as plain text.

Pass it to the container with `--env-file`. This keeps keys out of your shell history and off the command line. **Do not use `-e KEY=value` on the command line**, because the value ends up in shell history. Either way, anyone with Docker access on the host can read the container's environment with `docker inspect`, so restrict who can use Docker on shared servers.

For Docker Compose, keep the `.env` file in the same folder as the Compose file. Compose reads it automatically, and the Compose examples load it into the container with `env_file`.

---

## Quick Start

### Step 1 — Pull the image

```bash
docker pull chenp/synthadoc:latest
```

This step is optional the first time: `docker run` downloads the image automatically if it is not on your machine yet. Once an image is cached locally, though, `docker run` keeps using it, so run `docker pull` again whenever you want the newest `:latest` build.

### Step 2 — Install a wiki

The container serves a wiki folder that lives on the host, so create that folder first. You don't need Python or `synthadoc` on the host. Run `synthadoc install` in a **one-off container** that mounts the *parent* folder (`~/wikis`); it writes the new wiki there and exits (`--rm`):

Create the parent folder first (on Linux, Docker would otherwise create it owned by root):

**Windows:**
```bat
if not exist "%USERPROFILE%\wikis" mkdir "%USERPROFILE%\wikis"
```

**Linux / macOS:**
```bash
mkdir -p ~/wikis
```

> **Linux host whose user id is not 1000?** Run `id -u`. The container runs as uid 1000 and can write
> only to a folder that user owns. On a different uid, `synthadoc install` stops with
> `ERR-WIKI-003` and names both ids. Add `--user $(id -u):$(id -g)` to every `docker run` in this
> guide (or see [File Permissions on Linux Hosts](#d-file-permissions-on-linux-hosts)). Docker Desktop on
> Windows and macOS is not affected.

**Option A — Demo wiki** (used in this guide): pre-populated with sample pages, ready to query immediately:

**Windows:**
```bat
docker run --rm -v "%USERPROFILE%\wikis:/wikis" chenp/synthadoc:latest synthadoc install history-of-computing --target /wikis --demo
```

**Linux / macOS:**
```bash
docker run --rm -v ~/wikis:/wikis chenp/synthadoc:latest \
  synthadoc install history-of-computing --target /wikis --demo
```

**Option B — Template wiki**: scaffolded for a specific domain. Browse the 30 available templates first, then install:

**Windows:**
```bat
docker run --rm chenp/synthadoc:latest synthadoc templates list
docker run --rm -v "%USERPROFILE%\wikis:/wikis" chenp/synthadoc:latest synthadoc install my-market-wiki --target /wikis --template research/market-research
```

**Linux / macOS:**
```bash
docker run --rm chenp/synthadoc:latest synthadoc templates list

docker run --rm -v ~/wikis:/wikis chenp/synthadoc:latest \
  synthadoc install my-market-wiki --target /wikis --template research/market-research
```

**Option C — Custom domain wiki**: no template; describe the wiki with `--description`. We recommend always giving one: one or two full sentences (at least 10 words; a shorter one is refused) that become the wiki's scope in `wiki/purpose.md`. `--domain` is only a short label:

**Windows:**
```bat
docker run --rm -v "%USERPROFILE%\wikis:/wikis" chenp/synthadoc:latest synthadoc install my-wiki --target /wikis --description "Your wiki's scope in one or two sentences"
```

**Linux / macOS:**
```bash
docker run --rm -v ~/wikis:/wikis chenp/synthadoc:latest \
  synthadoc install my-wiki --target /wikis --description "Your wiki's scope in one or two sentences"
```

Install makes no LLM call, so no API key is needed for this step. `/wikis` is only the path inside the one-off container; the wiki is created on the host at `~/wikis/<name>`.

> **Installing a second wiki?** Each one-off container starts with an empty wiki registry, so `install` always assigns port 7070. Pass a free port explicitly for every additional wiki, e.g. `--port 7071`.

> **Already have `synthadoc` installed on the host?** `synthadoc install history-of-computing --target ~/wikis --demo` does the same thing. Its registry also assigns the next free port automatically.

---

This guide continues with the **Option A demo** (`history-of-computing`) to illustrate each step. If you installed a different wiki in Step 2, substitute its name wherever `history-of-computing` appears. After running the install command, you will see:

```
Wiki 'history-of-computing' installed.
  Port   7070
  Plugin Obsidian plugin ready
```

Note the assigned port (`7070` above) — you will use it in Step 4. Ignore any "Next steps" that mention `synthadoc use` or `synthadoc serve`; with Docker you start a container in Step 4 instead.

### Step 3 — Set your LLM provider

Open `~/wikis/history-of-computing/.synthadoc/config.toml`. The `[agents]` section has one active `default =` line and commented-out alternatives for every supported provider. It looks like this out of the box:

```toml
[agents]
default = { provider = "gemini", model = "gemini-2.5-flash-lite" }
# default = { provider = "anthropic", model = "claude-haiku-5-5" }
# default = { provider = "anthropic", model = "claude-sonnet-5-5", effort = "low" }
# default = { provider = "minimax", model = "MiniMax-M3", thinking = "disabled" }
# default = { provider = "deepseek", model = "deepseek-flash", thinking = "disabled" }
# default = { provider = "qwen", model = "qwen3.8-flash", thinking = "disabled" }
# default = { provider = "kimi", model = "kimi-k3", thinking = "disabled" }
# Local model, needs a GPU (see Ollama sidecar below for thinking and timeout notes):
# default = { provider = "ollama", model = "qwen3.5:4b", thinking = "disabled" }
# The claude-code and opencode providers need a local program and do not work in Docker.
```

**Which model do you need?** A small model is enough for every Synthadoc task: ingest, query, lint, and the agentic maintenance resolvers. **Claude Haiku 5.5** (smaller model), or **DeepSeek** (`deepseek-flash`, non-thinking) and **MiniMax M3** with `thinking = "disabled"`, covered the whole History of Computing demo in our testing; Sonnet or Opus are optional. Measured with Haiku 5.5: batch ingest of 17 pages about 4 cents, one lint run about 1 cent, the contradiction resolver on 2 pages about 2 cents, the orphan resolver on 5 pages about 7 cents. The Anthropic `effort = "low"` setting trims thinking overhead on Sonnet and Opus. A `workflow = { ... }` line under `[agents]` runs the maintenance resolvers on a small model.

To switch providers: **comment out the active line** and **uncomment the one you want**. For example, to switch to MiniMax:

```toml
[agents]
# default = { provider = "gemini", model = "gemini-2.5-flash-lite" }
default = { provider = "minimax", model = "MiniMax-M3", thinking = "disabled" }
# ...
```

Then make sure `~/wikis/.env` contains the API key for the provider you selected (e.g. `MINIMAX_API_KEY=...` for MiniMax, `ANTHROPIC_API_KEY=...` for Anthropic); see [API Key Setup](#api-key-setup) above. The provider in `config.toml` and the key in `.env` must match. If the expected key is missing, the container exits immediately on startup.

> **CLI providers (`opencode`, `claude-code`) are not supported inside Docker.** These providers work by shelling out to a local binary on the host machine. Inside a container neither binary is available, so Synthadoc will fail to start with `[ERR-PROV-003]`. Use any API-based provider instead (Anthropic, Gemini, OpenAI, DeepSeek, MiniMax, etc.). If you want a **no-API-key, locally-run** option, use the Ollama sidecar — see [Ollama sidecar](#local-llm-with-ollama-no-cloud-api-key) below.

### Step 4 — Start the container

Use the port that `synthadoc install` assigned (shown in Step 2) for both port numbers in `-p`. For the demo wiki that is 7070. The leading `127.0.0.1` keeps the server reachable from this machine only (see [Network access](#f-security)):

**Windows:**
```bat
docker run -d --name history-of-computing -v "%USERPROFILE%\wikis\history-of-computing:/wiki" -p 127.0.0.1:7070:7070 --env-file "%USERPROFILE%\wikis\.env" chenp/synthadoc:latest
```

**Linux / macOS:**
```bash
docker run -d \
  --name history-of-computing \
  -v ~/wikis/history-of-computing:/wiki \
  -p 127.0.0.1:7070:7070 \
  --env-file ~/wikis/.env \
  chenp/synthadoc:latest
```

Using the same port on both sides means the Obsidian plugin, Web UI, and any scripts that already point at `localhost:7070` work without any changes — whether the wiki is running in Docker or via `synthadoc serve` directly.

**Time zone.** The container's clock is UTC, and [scheduled jobs](#scheduled-jobs) run by that clock. To schedule in your local time, add `-e TZ=<your time zone>` to the command above, for example `-e TZ=America/New_York` (a name from the [tz database](https://en.wikipedia.org/wiki/List_of_tz_database_time_zones)). With Docker Compose, add `TZ` under the service's `environment`.

### Step 5 — Verify

**Check the container is running:**

```bash
docker ps
```

If it is missing from the list, it exited — check why:

```bash
docker logs history-of-computing
```

**Check the health endpoint:**

```bash
curl http://localhost:7070/health
```

Expected response:

```json
{"status": "ok", ...}
```

**Open the Web UI** in any browser:

```
http://localhost:7070/app
```

**Verify Obsidian:** open the `history-of-computing` vault in Obsidian (the same folder you installed in Step 2) and click the **bookmark icon** in the left navigator. The plugin connects to `localhost:7070` — the same address it used before Docker, so no settings change is needed.

---

### Step 6 — Share it with a team: sign-in and HTTPS (optional)

For a wiki several people use. A wiki only you use needs none of this. The roles, the ways to get a certificate and the checks are in the [authentication handbook](auth-handbook.md); this step is only what is different in Docker. The commands are for Linux and macOS; on Windows write the paths and line breaks as in [Step 4](#step-4--start-the-container).

**1. Get a certificate and key, then copy them into a Docker volume.** Make or obtain `cert.pem` and `key.pem` on the host (the handbook has the options, from a [self-signed certificate](auth-handbook.md#a-self-signed) to an [internal CA](auth-handbook.md#c-an-internal-ca-or-mkcert)), for example in `~/wikis/tls`. Then copy them into a volume with one throwaway container. The server runs as uid 1000 and refuses a key that other users can read (`ERR-CFG-007`), and a file mounted straight from a Windows or macOS host always looks readable by everyone, so a volume is the way that works on every platform:

**Linux / macOS:**
```bash
docker run --rm --user 0 --entrypoint sh \
  -v synthadoc-certs:/certs -v ~/wikis/tls:/src:ro chenp/synthadoc:latest \
  -c "cp /src/cert.pem /src/key.pem /certs/ && chown 1000 /certs/*.pem && chmod 644 /certs/cert.pem && chmod 400 /certs/key.pem"
```

The `1000` is the user id the container runs as. If you run it with `--user <uid>:<gid>` (see [File Permissions on Linux Hosts](#d-file-permissions-on-linux-hosts)), use that uid in `chown`, and add the same `--user` to the `docker run` in step 2.

**Windows:**
```bat
docker run --rm --user 0 --entrypoint sh -v synthadoc-certs:/certs -v "%USERPROFILE%\wikis\tls:/src:ro" chenp/synthadoc:latest -c "cp /src/cert.pem /src/key.pem /certs/ && chown 1000 /certs/*.pem && chmod 644 /certs/cert.pem && chmod 400 /certs/key.pem"
```

(With Docker Compose you can use [secrets](https://docs.docker.com/compose/how-tos/use-secrets/) instead: the server accepts a key mounted at `/run/secrets` as it is, and the `tls_cert` and `tls_key` paths in step 3 become `/run/secrets/<secret name>`.)

**2. Create the first admin.** Re-create the container with a state volume, so users and keys survive restarts, and with the certificates mounted read-only. It is still reachable from this machine only. Your wiki folder is not affected.

```bash
docker rm -f history-of-computing
docker run -d --name history-of-computing \
  -v ~/wikis/history-of-computing:/wiki \
  -v synthadoc-certs:/certs:ro \
  -v synthadoc-state:/state -e SYNTHADOC_HOME=/state \
  -p 127.0.0.1:7070:7070 \
  --env-file ~/wikis/.env \
  chenp/synthadoc:latest

docker exec -it history-of-computing synthadoc user add --name dan --role admin
```

**3. Turn on sign-in and HTTPS.** Stop the container:

```bash
docker stop history-of-computing
```

then edit the wiki's config **on the host**, `~/wikis/history-of-computing/.synthadoc/config.toml`. A new wiki's file already has the two lines `tls_cert = ""` and `tls_key = ""` under `[server]`: **fill those in** (a second `tls_cert` line stops the server with `ERR-CFG-003`, a duplicate key). The certificate paths are the paths **inside the container**:

```toml
[server]
tls_cert = "/certs/cert.pem"
tls_key  = "/certs/key.pem"

[auth]
enforce = true
```

**4. Start it again on the address your team reaches.** A published port cannot be changed on an existing container, so remove it and run it again with the same command as in step 2, with the port line changed to publish beyond this machine (`0.0.0.0:7070:7070`, or `0.0.0.0:443:7070` for the standard HTTPS port). `SYNTHADOC_ALLOW_PLAIN_HTTP` is not needed: the server speaks HTTPS itself.

**5. Check it.** Open `https://<your name>:7070/app` and sign in, then:

```bash
docker exec history-of-computing synthadoc audit events -n 5 --latest
```

You should see your `signin_ok`. The handbook's [Check your setup](auth-handbook.md#check-your-setup) says what else to look at.

**Renewing the certificate.** Replace the files on the host, run the copy command from step 1 again, then `docker restart history-of-computing`: the certificate is read only when the server starts. To change the certificate or key paths, edit `config.toml` the same way and restart.

---

## Naming the Wiki in the Web UI

The web UI shows the wiki name at the bottom of the left sidebar. In Docker every
wiki is mounted at `/wiki`, so it would always read "wiki". Set `SYNTHADOC_WIKI_NAME`
to show a meaningful label instead:

```yaml
services:
  synthadoc:
    environment:
      - SYNTHADOC_WIKI_NAME=personal-learning
```

or with `docker run`: `-e SYNTHADOC_WIKI_NAME=personal-learning`.

You usually don't need to set anything. `synthadoc install` and `init` write
`display_name = "<wiki name>"` under `[wiki]` in `.synthadoc/config.toml`, and that file
lives on the host volume you mount at `/wiki`, so the container shows the real wiki name
by default. `synthadoc backup restore --name` keeps it in step when you rename.

Resolution order: `SYNTHADOC_WIKI_NAME` env var, then `display_name` under `[wiki]` in
`.synthadoc/config.toml`, then the wiki folder name. The setting is display-only; CLI
commands and the wiki registry keep using the folder name. To change the label, edit the
config key (restart the container to apply):

```toml
[wiki]
display_name = "Personal Learning"
```

Wikis created before this setting existed have no `display_name`; add the line above, or
set the environment variable.

---

## Running CLI Commands Inside the Container

Any `synthadoc` CLI command can be run inside the container. Two things are
pre-configured so commands work without extra flags:

- **`SYNTHADOC_WIKI=/wiki`** is set in the image — the `-w` flag is not needed.
- **`WORKDIR /wiki`** is set in the image — relative paths like `raw_sources/report.pdf`
  resolve to `/wiki/raw_sources/report.pdf` automatically. Use the absolute path
  `/wiki/raw_sources/report.pdf` if you prefer to be explicit.

> **Sources outside the wiki folder.** A container can only read what is mounted into it, and the
> server refuses file paths outside the wiki root unless `allow_external_paths` is on (it is **off by
> default** and is a server-side setting, not something a client can switch on; see
> [Security](#f-security)). In Docker, copy the files into the wiki's `raw_sources/` folder on the
> host (it is the mounted volume) and ingest them as `raw_sources/<file>`.

> **Why `--wait` matters in `docker exec`**
>
> Many `synthadoc` commands (lint, scaffold, workflow) queue a background job
> on the server and return immediately. Without `--wait`, `docker exec` exits
> right after queuing — before the job finishes — and you see no results.
> Add `--wait` to keep the process alive until the job completes.

All examples below use `history-of-computing` as the container name (the demo wiki from Quick Start). Substitute your own container name — whatever you passed to `--name` in `docker run`, or the `container_name:` in your Compose file (e.g. `synthadoc-wiki`).

If you are using Docker Compose, you can also address the container by its
**service name** using `docker compose exec <service-name>` — for example,
`docker compose exec sd-server synthadoc query "..."`. Either form works;
`docker exec` is shown here because it is universal.

### Querying the wiki

```bash
# Ask a question — streams the answer token by token
docker exec history-of-computing synthadoc query "Who is Turing and his major contributions in the field?"

# Force a fresh LLM call (skip the query cache)
docker exec history-of-computing synthadoc query "What were the key milestones in the development of the internet?" --no-cache
```

### Ingesting content

```bash
# Ingest a single file (relative path resolves from /wiki/)
docker exec history-of-computing synthadoc ingest raw_sources/report.pdf

# Batch-ingest an entire folder
docker exec history-of-computing synthadoc ingest raw_sources/ --batch

# Ingest a URL
docker exec history-of-computing synthadoc ingest https://example.com/article

# Ingest via web search (Tavily) — requires TAVILY_API_KEY in container env
docker exec history-of-computing synthadoc ingest "search for: IFRS 17 insurance contract accounting"

# Watch job progress after queuing (ingest returns immediately)
docker exec history-of-computing synthadoc jobs list --sort created_at --order desc
```

### Linting

```bash
# Enqueue lint and wait for completion (--wait keeps docker exec alive)
docker exec history-of-computing synthadoc lint run --wait

# Show lint report (contradictions, orphan pages, adversarial findings)
docker exec history-of-computing synthadoc lint report

# Lint with URL source availability check
docker exec history-of-computing synthadoc lint run --check-urls --wait
```

### Agentic workflows

```bash
# List all available workflows
docker exec history-of-computing synthadoc workflow list

# Re-ingest all stale pages (agentic loop, streams progress)
docker exec history-of-computing synthadoc workflow run --name ingest-lint

# Run the contradiction resolver (interactive — approves rewrites one by one)
docker exec -it history-of-computing synthadoc workflow run --name contradiction-resolver

# Undo a contradiction-resolver fix — restores the page's pre-fix snapshot
docker exec history-of-computing synthadoc workflow run --name contradiction-resolver roll back alan-turing

# Scan and fix broken wikilinks
docker exec -it history-of-computing synthadoc workflow run --name broken-wikilinks

# Fix broken ^[file:L-L] citation markers
docker exec -it history-of-computing synthadoc workflow run --name broken-citation-resolver

# Content health resolver (v1.5.0) — fix duplicate/thin/empty sections and broken
# markdown structure; side-by-side diff approval per page, snapshot before every write
docker exec -it history-of-computing synthadoc workflow run --name content-health
docker exec -it history-of-computing synthadoc workflow run --name content-health --slug alan-turing

# Review or undo content health fixes
docker exec history-of-computing synthadoc workflow run --name content-health list
docker exec history-of-computing synthadoc workflow run --name content-health roll back alan-turing
```

Use `-it` for any workflow that asks for confirmation; without a TTY the prompts cannot be answered. The same workflows are available in the Web UI at `http://localhost:7070/app`, where the content health resolver is pre-prompted at session start whenever flagged pages exist.

### Scaffold

```bash
# Regenerate index.md, AGENTS.md, and purpose.md using the LLM
# (queues a background job; monitor with jobs list)
docker exec history-of-computing synthadoc scaffold
docker exec history-of-computing synthadoc jobs list --sort created_at --order desc
```

### Lifecycle (promote, archive, restore)

Pages start as `draft`. Use `lifecycle activate` to promote a reviewed page
to `active`, or `lifecycle archive` to retire it.

```bash
# Promote a draft page to active
docker exec history-of-computing synthadoc lifecycle activate quarterly-report-q3 --reason "Reviewed and approved"

# Archive a superseded page
docker exec history-of-computing synthadoc lifecycle archive old-market-analysis --reason "Superseded by 2026 report"

# Restore an archived page back to draft
docker exec history-of-computing synthadoc lifecycle restore old-market-analysis --reason "Needed for comparison"

# Show full lifecycle event log
docker exec history-of-computing synthadoc lifecycle log

# Show lifecycle history for one page
docker exec history-of-computing synthadoc lifecycle history quarterly-report-q3
```

### Scheduled jobs

Cron times follow the container's clock: UTC unless you set [`TZ`](#step-4--start-the-container). Check it with `docker exec history-of-computing date`. Existing schedules keep their cron times when you change the time zone.

```bash
# List all registered scheduled jobs
docker exec history-of-computing synthadoc schedule list

# Schedule a nightly lint (cron: 2 AM every day)
docker exec history-of-computing synthadoc schedule add --op "lint run" --cron "0 2 * * *"

# Apply schedules declared in config.toml [schedule] blocks
docker exec history-of-computing synthadoc schedule apply
```

### Users and API keys (sign-in on)

With `[auth] enforce = true`, create people and keys inside the container. Use `-it` for commands that ask for a password, so what you type is hidden, and plain `docker exec` (no `--user`) so the command runs as the user the server runs as:

```bash
docker exec -it history-of-computing synthadoc user add --name dan --role admin
docker exec -it history-of-computing synthadoc user passwd alice --temporary
docker exec history-of-computing synthadoc key create --name ci-ingest --role contributor --expires 90d
docker exec history-of-computing synthadoc user list
docker exec history-of-computing synthadoc key list
```

A program on another machine, such as a pipeline that uses the [Python SDK](../sdk/python/README.md) (beta, `pip install synthadoc-sdk`), connects to the published HTTPS port with one of these keys. The server needs sign-in and HTTPS on (Step 6), and the certificate must list the address the program uses.

Turning enforcement on, where the keys live (`/state`) and the roles are in the [authentication handbook](auth-handbook.md#8-docker-and-host-differences); the same steps on a host are in [Step 28 of the quick start](user-quick-start-guide.md#step-28--share-the-wiki-sign-in-roles-and-https).

### Monitoring and audit

```bash
# Show all recent jobs (newest first)
docker exec history-of-computing synthadoc jobs list --sort created_at --order desc

# Server health and version
docker exec history-of-computing synthadoc status

# Ingest cost and history
docker exec history-of-computing synthadoc audit history

# Backup the wiki to a zip file (lands in the mounted /wiki folder)
docker exec history-of-computing synthadoc backup
```

---

## Accessing the Web UI and Obsidian

Both interfaces are available automatically the moment the container starts — no extra steps or flags needed.

### Web UI

The HTTP server the container runs also serves the Web UI. Because the port mapping is symmetric (`-p 127.0.0.1:7070:7070`), the URL is identical to what you would use with a native `synthadoc serve`:

| Client | URL |
|---|---|
| Browser (Web UI) | `http://localhost:7070/app` |
| Obsidian plugin (Server URL) | `http://localhost:7070` |
| MCP client | `http://localhost:7070/mcp` |
| Health check / scripts | `http://localhost:7070/health` |

For a second wiki on port 7071, substitute `7071` throughout.

For a team or remote server, replace `localhost` with the server's IP or hostname:
```
http://192.168.1.50:7070/app        # Web UI
http://192.168.1.50:7070/mcp        # MCP client
```

### Obsidian Plugin

Open the wiki folder (`~/wikis/history-of-computing`) as an Obsidian vault — the volume mount means the wiki files exist on both the host and inside the container, so Obsidian reads them directly with no Docker-specific configuration.

The Synthadoc plugin connects to `http://localhost:7070` — the same address it uses for a native `synthadoc serve` session. No URL change is needed. Click the **bookmark icon** in the left navigator to verify the connection.

### MCP Client

Point your MCP client (Claude Desktop, Claude Code, etc.) at the host port:
```
http://localhost:<host-port>/mcp
```
No change to how MCP is configured — just substitute the host port for whatever you would use locally.

> **Note:** The container serves HTTP, Web UI, and MCP over HTTP (`/mcp`) all on the same port — no extra configuration needed. MCP stdio is not used in Docker (it requires a direct process connection). If you want to disable the `/mcp` endpoint, override the CMD with `--http-only`.

### Team deployments

On a shared server, the Web UI (`http://<server>:<port>/app`) becomes the primary interface for teammates who don't have Obsidian set up locally. Obsidian is the wiki owner's tool, used on the machine that holds the wiki folder; do not share that folder with teammates over the network, because anyone who can reach the files bypasses sign-in and roles. Before teammates, partners or vendors use it, turn on sign-in and roles (see [Users and API keys](#users-and-api-keys-sign-in-on) and the [authentication handbook](auth-handbook.md)), and decide who reviews new pages: the web UI's **Review** tab stays empty until a [staging policy](user-quick-start-guide.md#step-18--configure-candidates-staging) is set.

---

## Configuration

Synthadoc reads its configuration from `.synthadoc/config.toml` inside the wiki directory. Because the wiki is mounted as a volume, you edit this file on the host, with no image rebuild. The server reads `config.toml` only at startup, so **restart the container after every change**:

```toml
# ~/wikis/history-of-computing/.synthadoc/config.toml

[server]
# Set by install. Map it one to one: -p 127.0.0.1:7070:7070
port = 7070

# Leave as it is: the container's start command passes --host 0.0.0.0.
host = "127.0.0.1"

[agents]
default = { provider = "minimax", model = "MiniMax-M3", thinking = "disabled" }
```

```bash
docker restart history-of-computing
```

`docker restart` re-reads `config.toml` but **not** `.env`. The container's environment is fixed when it is created. If you add or change an API key in `.env`, remove and re-create the container instead (see [Troubleshooting](#h-troubleshooting)).

To try another provider without editing `config.toml`, re-create the container with `--provider`, appending the full start command (`synthadoc serve -w /wiki --host 0.0.0.0`) and the override:

**Windows:**
```bat
docker rm -f history-of-computing
docker run -d --name history-of-computing -v "%USERPROFILE%\wikis\history-of-computing:/wiki" -p 127.0.0.1:7070:7070 --env-file "%USERPROFILE%\wikis\.env" chenp/synthadoc:latest synthadoc serve -w /wiki --host 0.0.0.0 --provider openai
```

**Linux / macOS:**
```bash
docker rm -f history-of-computing
docker run -d \
  --name history-of-computing \
  -v ~/wikis/history-of-computing:/wiki \
  -p 127.0.0.1:7070:7070 \
  --env-file ~/wikis/.env \
  chenp/synthadoc:latest \
  synthadoc serve -w /wiki --host 0.0.0.0 --provider openai
```

`.env` must contain that provider's key (here `OPENAI_API_KEY`).

### Semantic search

The image includes [semantic search](design.md#semantic-search) (`fastembed` and the ~65 MB embedding model, built in so containers never download it). Wikis created with this version have `vector = "auto"` in `config.toml`, so semantic search is on in the container with nothing to do. A wiki created with an earlier version has `vector = false` (the server logs a one-line reminder at startup that semantic search is available); to turn it on, change it and restart:

```toml
[search]
vector = "auto"
```

Pages and questions in Chinese, Japanese or Korean stay on keyword search automatically (the embedding model is English-only), so a mixed-language wiki gets semantic search for its English pages; see the [user guide, Appendix N](user-quick-start-guide.md#appendix-n--semantic-search).

On the first start the server embeds every page in the background (a few minutes for a couple of thousand pages); search answers with BM25 until it finishes. Embeddings are stored in the wiki's `.synthadoc/embeddings.db`, on the mounted volume, so later restarts only embed pages that changed.

To build a smaller BM25-only image, leave the extra out:

```bash
docker build --build-arg SYNTHADOC_EXTRAS= -t synthadoc:bm25 .
```

---

## Maintenance

Examples below use `history-of-computing` as the container name. Substitute your own container name throughout.

### Health check

The image includes a HEALTHCHECK that polls `/health` every 30 seconds on the port set in the wiki's `.synthadoc/config.toml` (so a wiki installed on 7071 is checked on 7071):

```bash
docker inspect --format='{{.State.Health.Status}}' history-of-computing
# healthy | starting | unhealthy
```

If the status is `unhealthy`, check the logs (see below) and try the health endpoint directly:

```bash
curl http://localhost:7070/health
```

With sign-in on (`[auth] enforce = true`) the check also fails when the server cannot use its
secret folder, for example a `/state` volume that belongs to another user. `/health` then answers
`{"status": "degraded", ...}` and the logs say which folder and which users. Give the folder to
the server's user, then **restart the container**: the server makes its local admin key and admin
listener only at start, so until then `synthadoc status` and `synthadoc stop` fail with "this wiki
requires a key", and `/health` keeps answering `degraded` ("the local admin key is not loaded;
restart the server"). After the restart the status is `healthy`.

**Podman** shows no health status for this image: Podman drops the image's HEALTHCHECK when it
pulls or loads an image in OCI format, and that includes `chenp/synthadoc` from Docker Hub. Always
give it the check yourself:
`--health-cmd "python /usr/local/bin/synthadoc-healthcheck.py" --health-interval 30s`, then
`podman healthcheck run <name>`. Podman runs the timed checks through systemd; on a host without it
(a minimal VM, some containers) only `podman healthcheck run` works. To keep the image's own
HEALTHCHECK when you build with Podman, use `podman build --format docker` (the default OCI format
ignores it with a warning).

### Pinning a version

`latest` always pulls the newest release, which can introduce breaking changes. For a stable deployment, pin to a specific release tag:

**Windows:**
```bat
docker pull chenp/synthadoc:1.6.1
docker run -d --name history-of-computing -v "%USERPROFILE%\wikis\history-of-computing:/wiki" -p 127.0.0.1:7070:7070 --env-file "%USERPROFILE%\wikis\.env" chenp/synthadoc:1.6.1
```

**Linux / macOS:**
```bash
docker pull chenp/synthadoc:1.6.1
docker run -d \
  --name history-of-computing \
  -v ~/wikis/history-of-computing:/wiki \
  -p 127.0.0.1:7070:7070 \
  --env-file ~/wikis/.env \
  chenp/synthadoc:1.6.1
```

### Viewing logs

```bash
# Live logs (follow)
docker logs -f history-of-computing

# Last 100 lines
docker logs --tail 100 history-of-computing
```

Synthadoc also writes structured logs to `.synthadoc/logs/` inside the wiki directory on the host.

### Updating the image

Pull the latest build, then recreate the container. Wiki data is safe — it lives in the host volume, not inside the container:

**Windows:**
```bat
docker pull chenp/synthadoc:latest
docker stop history-of-computing
docker rm history-of-computing
docker run -d --name history-of-computing -v "%USERPROFILE%\wikis\history-of-computing:/wiki" -p 127.0.0.1:7070:7070 --env-file "%USERPROFILE%\wikis\.env" chenp/synthadoc:latest
```

**Linux / macOS:**
```bash
docker pull chenp/synthadoc:latest
docker stop history-of-computing
docker rm history-of-computing
docker run -d \
  --name history-of-computing \
  -v ~/wikis/history-of-computing:/wiki \
  -p 127.0.0.1:7070:7070 \
  --env-file ~/wikis/.env \
  chenp/synthadoc:latest
```

Then refresh the Obsidian plugin stored in the vault so it matches the new server version:

```bash
docker exec history-of-computing synthadoc plugin install
```

You can also use `plugin upgrade` and `templates sync` directly inside the container — they fall back to `SYNTHADOC_WIKI` (set to `/wiki` in the image) automatically:

```bash
# Upgrade the Obsidian plugin in the running container
docker exec history-of-computing synthadoc plugin upgrade

# Re-sync wiki content from the original template or demo
docker exec history-of-computing synthadoc templates sync

# Force a full re-sync (overwrites local changes)
docker exec history-of-computing synthadoc templates sync --force
```

These commands read `.synthadoc/origin.json` (written at install time) to determine which template or demo to sync from. If that file is missing or corrupted, restore it with:

```bash
# Restore origin for a template-based wiki (e.g. ai-research)
docker exec history-of-computing synthadoc templates set-origin ai-research/main

# Restore origin for a demo-based wiki (e.g. history-of-computing)
docker exec history-of-computing synthadoc templates set-origin history-of-computing
```

`origin.json` also records the wiki's registry name (`wiki_name`). `templates sync` uses it to fill the `<wiki>` placeholder in `seeds.md`, so the commands there keep `-w <your-wiki-name>` instead of becoming `-w wiki` (inside the container the folder is always `/wiki`). Wikis installed before this field existed fall back to `wiki`; record the name once with:

```bash
docker exec history-of-computing synthadoc templates set-origin ai-research/main --wiki-name my-wiki-name
```

### Several wikis on one host

Run one container per wiki and size them yourself: `synthadoc serve --all` is a host-level command that starts native processes and does not apply inside the image. Each idle wiki server needs a few hundred MB, so limit container memory (`docker run --memory 1g ...`) and keep the total under your host's capacity. For native installs, `synthadoc serve --all --max-memory 6GB` enforces a total (a unit is required).

### Stop and restart

```bash
# Stop the container (preserves it; can be restarted)
docker stop history-of-computing

# Start it again
docker start history-of-computing

# Restart in one step (needed after editing config.toml; does not re-read .env)
docker restart history-of-computing
```

Restarting is safe for cached answers (v1.5.2): the wiki's change counter (epoch) is persisted in the wiki database and resumes at a higher value after every start, so a restarted container never serves an answer cached against older wiki content, including cross-wiki answers cached by peer containers. `synthadoc cache clear` keeps the counter, so it cannot cause stale hits either.

### Tear down

Stops and permanently removes the container. The wiki files on the host are untouched:

```bash
docker stop history-of-computing
docker rm history-of-computing
```

### Uninstalling a wiki installed via Docker

When a wiki is installed with the one-off container (`docker run --rm … synthadoc install`), the container writes the registry to its own ephemeral filesystem. Because the container exits with `--rm`, that registry is discarded — the host's `~/.synthadoc/wikis.json` is never updated.

Running `synthadoc uninstall <name>` on the host handles this automatically:

1. If the wiki is not in the host registry, Synthadoc scans `~/wikis/<name>` for a valid wiki folder.
2. If found, it shows a message noting the wiki was likely Docker-installed, then proceeds with the usual two-step confirmation before deleting the folder.
3. If the folder is not found either, Synthadoc exits with an error and shows the path to remove manually.

**Example** — uninstalling the demo wiki installed via Docker:

```bat
synthadoc uninstall history-of-computing
```

You will see something like:

```
Wiki 'history-of-computing' is not registered on this host (it was likely installed via Docker).
The wiki folder was found at: C:\Users\you\wikis\history-of-computing

Delete wiki 'history-of-computing' at C:\Users\you\wikis\history-of-computing and all its contents? [y/N]: y
Type 'history-of-computing' to confirm permanent deletion: history-of-computing
Wiki 'history-of-computing' removed.
```

If you also want to remove the stopped container (it was torn down already with `docker stop`/`docker rm`), there is nothing extra to do — the container is already gone and only the wiki folder remains.

### Backup

The built-in backup command is the safest option, because it snapshots the databases consistently while the server runs. It works the same on every platform:

```bash
docker exec history-of-computing synthadoc backup
# The .zip lands in the wiki folder on the host (~/wikis/history-of-computing/)
```

The zip holds the whole wiki, `audit.db` included, so it is created readable by its owner only (and a folder `--output` makes is `700`). To let another account read it, change that on purpose.

Alternatively, stop the container and archive the wiki folder like any directory:

**Windows:**
```bat
docker stop history-of-computing
tar -czf history-of-computing-backup.tar.gz -C "%USERPROFILE%\wikis" history-of-computing
docker start history-of-computing
```

**Linux / macOS:**
```bash
docker stop history-of-computing
tar -czf history-of-computing-backup-$(date +%Y%m%d).tar.gz -C ~/wikis history-of-computing
docker start history-of-computing
```

---

## Appendix

### A. Platform-Native Runtimes

#### macOS 26+ (Apple Silicon — M1 or later)

Apple's built-in `container` tool ships with macOS 26 (Tahoe) and runs OCI images without Docker Desktop. Replace `docker` with `container` in every command in this guide, including the one-off install in Step 2 (`container run --rm -v ~/wikis:/wikis chenp/synthadoc:latest synthadoc install …`):

```bash
container run -d \
  --name history-of-computing \
  -v ~/wikis/history-of-computing:/wiki \
  -p 127.0.0.1:7070:7070 \
  --env-file ~/wikis/.env \
  chenp/synthadoc:latest
```

> **Intel Macs (Mac Pro 2019, MacBook Air/Pro pre-2020):** Apple's `container` tool requires Apple Silicon. Use Docker Desktop on Intel hardware.

#### Windows 11 (WSL 2.9.3+)

WSL Containers (`wslc`) ship with WSL 2.9.3+ on Windows 11. Run these inside a WSL shell, where the Linux / macOS commands of this guide apply, with `wslc` in place of `docker` (including the Step 2 one-off install):

```bash
wslc run -d \
  --name history-of-computing \
  -v ~/wikis/history-of-computing:/wiki \
  -p 127.0.0.1:7070:7070 \
  --env-file ~/wikis/.env \
  chenp/synthadoc:latest
```

> **Windows performance tip:** keep your wiki folder inside the WSL2 filesystem (e.g. `/home/yourname/wikis/history-of-computing`) rather than on the Windows drive (`/mnt/c/Users/...`). Volume mounts from the Windows drive are significantly slower for file-heavy operations like ingest.

> **Docker Compose** is not yet supported by `wslc`. Use Docker Desktop if you need Compose.

---

### B. Docker Compose

Ready-made Compose files live in [`docker/compose/`](https://github.com/axoviq-ai/synthadoc/tree/main/docker/compose) on GitHub. You don't need to clone the repo: download the one you need into your wikis folder (`~/wikis`), next to your `.env` file. Compose reads `.env` from the same folder, and the examples load your API keys from it with `env_file`. Compose requires Docker Desktop on Windows and macOS (the platform-native tools do not support Compose yet).

Run all `docker compose` commands from `~/wikis`.

#### Single wiki

**Windows:**
```bat
cd /d "%USERPROFILE%\wikis"
curl -fsSL -o docker-compose.yml https://raw.githubusercontent.com/axoviq-ai/synthadoc/main/docker/compose/single-wiki.yml
```

**Linux / macOS:**
```bash
cd ~/wikis
curl -fsSL -o docker-compose.yml https://raw.githubusercontent.com/axoviq-ai/synthadoc/main/docker/compose/single-wiki.yml
```

Add the wiki path to `~/wikis/.env` (alongside your API key), then start:

```bash
# ~/wikis/.env
# macOS: WIKI_PATH=/Users/yourname/wikis/history-of-computing
WIKI_PATH=/home/yourname/wikis/history-of-computing
MINIMAX_API_KEY=sk-...
```

On Windows, use forward slashes: `WIKI_PATH=C:/Users/yourname/wikis/history-of-computing`. Backslashes break volume mounts.

```bash
docker compose up -d
```

Access at `http://localhost:7070/app`.

Run a CLI command inside the running container:

```bash
docker compose exec sd-server synthadoc ingest raw_sources/report.pdf
```

#### Multiple wikis

Download `multi-wiki.yml` into `~/wikis` (see Step 1 below). It is pre-configured for the two demo wikis used in this guide (`history-of-computing` on 7070, `ai-research` on 7071). If you are using different wikis or ports, do a search-and-replace — the header comment in the file tells you exactly what to change.

**Step 0 — Install both demo wikis** (skip if you already have two wikis). The second wiki needs an explicit `--port`, because a one-off container cannot see which ports earlier installs took:

**Windows:**
```bat
if not exist "%USERPROFILE%\wikis" mkdir "%USERPROFILE%\wikis"
docker run --rm -v "%USERPROFILE%\wikis:/wikis" chenp/synthadoc:latest synthadoc install history-of-computing --target /wikis --demo
docker run --rm -v "%USERPROFILE%\wikis:/wikis" chenp/synthadoc:latest synthadoc install ai-research --target /wikis --demo --port 7071
```

**Linux / macOS:**
```bash
mkdir -p ~/wikis
docker run --rm -v ~/wikis:/wikis chenp/synthadoc:latest \
  synthadoc install history-of-computing --target /wikis --demo
docker run --rm -v ~/wikis:/wikis chenp/synthadoc:latest \
  synthadoc install ai-research --target /wikis --demo --port 7071
```

**Step 1 — Download the Compose file and set `.env`**

**Windows:**
```bat
cd /d "%USERPROFILE%\wikis"
curl -fsSL -o multi-wiki.yml https://raw.githubusercontent.com/axoviq-ai/synthadoc/main/docker/compose/multi-wiki.yml
```

**Linux / macOS:**
```bash
cd ~/wikis
curl -fsSL -o multi-wiki.yml https://raw.githubusercontent.com/axoviq-ai/synthadoc/main/docker/compose/multi-wiki.yml
```

```bash
# ~/wikis/.env  (same folder as multi-wiki.yml)
MINIMAX_API_KEY=sk-...
WIKI_A_PATH=/home/yourname/wikis/history-of-computing
WIKI_B_PATH=/home/yourname/wikis/ai-research
```

On Windows: use forward slashes (`C:/Users/yourname/wikis/...`). Backslashes break volume mounts.

**Step 2 — Start**

```bash
docker compose -f multi-wiki.yml up -d
```

Both containers should reach `(healthy)` within 30 seconds:

```bash
docker compose -f multi-wiki.yml ps
```

**Debugging**

```bash
# View logs
docker compose -f multi-wiki.yml logs sd-server-a --tail 50
docker compose -f multi-wiki.yml logs sd-server-b --tail 50

# Recreate one container after editing the yml or a wiki's config.toml
docker compose -f multi-wiki.yml up -d --force-recreate sd-server-a

# Recreate both
docker compose -f multi-wiki.yml up -d --force-recreate
```

See the header comment in `multi-wiki.yml` for a full troubleshooting guide including common cross-wiki error causes.

#### Cross-wiki queries

Cross-wiki queries fan out a single question across multiple wiki containers and return one unified answer. Each container exposes both a `/retrieve` endpoint (responds to other wikis) and a `/cross-wiki/query` endpoint (acts as coordinator). Any running container can coordinate a query.

**How it works — no routing file required**

By default, the coordinator picks which wikis to search automatically: it reads each wiki's domain description from the registry and asks the LLM to select the most relevant ones for your question. You do not need to configure anything beyond starting the containers.

In Docker Compose, containers on the same network reach each other by **service name** rather than `localhost`. `multi-wiki.yml` gives the coordinator (`sd-server-a`) a cross-wiki registry through its `configs:` block, mounted at `/home/synthadoc/.synthadoc/wikis.json`. Each peer entry has a `host` set to its service name (`sd-server-a`, `sd-server-b`), so the coordinator reaches peers without any extra steps. If you rename services, wikis, or ports, update that block to match.

**Step 1 — Start the multi-wiki stack**

```bash
docker compose -f multi-wiki.yml up -d
```

Verify both containers are running:

```bash
docker compose -f multi-wiki.yml ps
```

**Step 2 — Query from the web UI**

Open the coordinator wiki's web UI in your browser (e.g. `http://localhost:7070/app`). In the Chat tab, click the **🌐** globe icon at the right end of the message input bar to enable cross-wiki mode. A context bar appears showing which wikis will be searched:

```
🌐  Querying across: history-of-computing · ai-research
```

Type your question and submit. The coordinator fans out to all running peer containers, merges the results, and returns one synthesised answer. Citations show the source wiki: `[history-of-computing]  Alan Turing`.

If you are using the **history-of-computing** and **ai-research** demo wikis, try this query to see results from both:

> *How did Alan Turing's theoretical work on computation influence the foundations of modern artificial intelligence?*

After the response the bar updates to show what was actually reached:

```
🌐  Searched: history-of-computing · ai-research
```

If a peer was unreachable, it is flagged inline: `⚠ ai-research offline`. With sign-in on, a peer that has not been linked is flagged as `⚠ ai-research not linked` instead (see [Cross-wiki](auth-handbook.md#7-cross-wiki)). Either way the coordinator still returns an answer from the available wikis.

**Step 3 — Handle an offline wiki**

If a peer container is stopped, the coordinator degrades gracefully: it answers from the wikis that responded and notes which were unreachable. Restart a stopped wiki and re-query to include it:

```bash
docker compose -f multi-wiki.yml start sd-server-b
```

**CLI alternative**

You can also run a cross-wiki query from the command line by targeting the coordinator container:

```bash
docker compose -f multi-wiki.yml exec sd-server-a synthadoc query --cross-wiki "How did early computing hardware influence AI research?"
```

**Optional: keyword-based routing override**

For large stacks (three or more wikis) where you want deterministic wiki selection rather than LLM-based routing, you can create `CROSS_WIKI_ROUTING.md` in the coordinator container's config directory. This is a plain-text file that maps keywords to wiki groups:

```bash
docker compose -f multi-wiki.yml exec sd-server-a synthadoc cross-wiki routing init   # scaffold the file, then edit to taste
```

When the file is present, the LLM routing call is skipped and keyword matching is used instead. This is optional — skip it for most setups.

> For full cross-wiki details (citation format, SSE events, routing file syntax) see [Appendix L — Cross-Wiki Queries](user-quick-start-guide.md#appendix-l--cross-wiki-queries) in the Quick-Start Guide.

---

#### Local LLM with Ollama (no cloud API key)

Download the Compose file into `~/wikis` and set `WIKI_PATH` in `~/wikis/.env` as for a single wiki (no API key needed):

**Windows:**
```bat
cd /d "%USERPROFILE%\wikis"
curl -fsSL -o with-ollama.yml https://raw.githubusercontent.com/axoviq-ai/synthadoc/main/docker/compose/with-ollama.yml
```

**Linux / macOS:**
```bash
cd ~/wikis
curl -fsSL -o with-ollama.yml https://raw.githubusercontent.com/axoviq-ai/synthadoc/main/docker/compose/with-ollama.yml
```

```bash
docker compose -f with-ollama.yml up -d

# Pull a model into Ollama
docker compose -f with-ollama.yml exec ollama ollama pull qwen3.5:4b
```

Then point the wiki at Ollama: in `config.toml`, comment out the active `default =` line under `[agents]` and add this one (don't add a separate `[agents.default]` table, which would duplicate `default`). Restart the stack afterwards:

```toml
[agents]
default = { provider = "ollama", model = "qwen3.5:4b", thinking = "disabled", base_url = "http://ollama:11434" }
```

```bash
docker compose -f with-ollama.yml restart sd-server
```

**The local Ollama LLM needs a GPU to be usable — not Synthadoc itself or the `sd-server` container.** CPU-only inference of the model is impractically slow for real wiki queries (about 15 minutes for one query on an i7 laptop; see [Running Ollama without a GPU](user-quick-start-guide.md#running-ollama-without-a-gpu)). On a Linux host with an NVIDIA GPU, uncomment the `deploy:` GPU reservation block in `with-ollama.yml`'s `ollama` service (requires the `nvidia-container-toolkit`). **On macOS, Docker Desktop cannot pass a Metal GPU through to a Linux container at all** — run `ollama serve` natively on the host instead (it gets full Metal acceleration there) and point `base_url` at `http://host.docker.internal:11434` rather than using the Compose file's `ollama` sidecar service. `thinking = "disabled"` above also matters: local models default to extended chain-of-thought that adds latency for no quality benefit. If your GPU's VRAM is limited, add `max_num_ctx = <N>` to the `default =` line too — the provider's own default (65536) is sized for system RAM, not VRAM.

---

### C. CI/CD — Scheduled Ingest

See `docker/examples/github-actions-ingest.yml` for a complete GitHub Actions workflow that runs daily batch ingest and lint against a running container on a self-hosted runner.

Key pattern:

```yaml
- name: Trigger batch ingest
  run: |
    # No -w needed — the container sets SYNTHADOC_WIKI=/wiki automatically
    docker exec synthadoc-wiki synthadoc ingest raw_sources/ --batch
```

The container must already be running on the runner host (started by your Compose stack or a systemd/launchd service).

---

### D. File Permissions on Linux Hosts

> **macOS / Windows:** Docker Desktop maps file ownership transparently through
> its virtual machine layer. This section does not apply to those platforms.

The container process runs as **uid 1000** (an internal user named `synthadoc`).
Docker maps uids numerically — it does not look up user names — so the container
can write to a host directory only if the directory's owner uid matches the
process uid (1000).

**You do not need to create any user account on your host.** The fix is purely
about which uid owns the directory.

#### Step 1 — Check your host uid

```bash
id -u    # prints your numeric user id, e.g. 1000 or 1001
```

#### Step 2 — Pick the right fix

**Your host uid is already 1000** (the first user on most Linux systems):

No action needed. The container's uid 1000 and your uid 1000 match — Docker
mounts the directory and both sides can read and write it without any changes.

**Your host uid is NOT 1000:**

Option A — tell Docker to run the container as your uid (recommended, no sudo). The image runs
as any user id from this release on; **images up to 1.5.7 cannot** (the `synthadoc` command is
unreadable to other users, so the container stops with *Permission denied*), so use Option B
with those:

```bash
docker run -d \
  --name history-of-computing \
  --user $(id -u):$(id -g) \
  -v ~/wikis/history-of-computing:/wiki \
  -p 127.0.0.1:7070:7070 \
  --env-file ~/wikis/.env \
  chenp/synthadoc:latest
```

In Docker Compose, add a `user` key to the service:

```yaml
services:
  sd-server:
    image: chenp/synthadoc:latest
    user: "1001:1001"   # replace with your uid:gid from `id -u` / `id -g`
    ...
```

Option B — change the host directory ownership to uid 1000 (requires sudo):

```bash
sudo chown -R 1000:1000 ~/wikis/history-of-computing
```

This permanently assigns the directory to uid 1000. Useful on servers where you
always want containers to own the wiki data and your personal account is a
separate uid for administration only. The cost: your own account can no longer edit the wiki's
files (for example `.synthadoc/config.toml`) or delete the folder without `sudo`.

**Docker created the folder for you.** If a `-v` path did not exist, Docker makes it owned by
root, and neither a uid-1000 container nor `--user` can write it. Create the folder yourself
first (`mkdir -p ~/wikis`, as in Step 2), or `sudo chown` it. Serving an empty folder Docker made
stops with `ERR-WIKI-002` (no `wiki/` subfolder); installing into a root-owned parent stops with
`ERR-WIKI-003`, which says the same.

**Rootless Docker and Podman.** The container's user ids are mapped, so a folder you own looks
like it belongs to root inside the container, and uid 1000 there maps to a different host user.
Docker's rootless mode: run the container as root inside (`--user 0:0`), which is your own user
on the host. Podman: add `--userns=keep-id --user $(id -u):$(id -g)`. Both were run against this
image on Ubuntu 24.04 (rootless Docker 29.10 and Podman 4.9) and work: install, server, sign-in and
`docker exec --user 0` under rootless Docker. Rootless Docker and Podman are tested on that setup only.

**With sign-in on and `SYNTHADOC_HOME=/state`.** A new named volume on `/state` is writable by
any user id, and each user keeps its own private folder inside it. A volume you created earlier
keeps its owner: give it to the user the container runs as. A folder Docker made for you on `/state`
belongs to root: with sign-in on, the server then starts without its admin listener and `synthadoc
user add` stops with a message naming the folder and the two user ids. Give the folder to the
server's user (`sudo chown -R <uid> <folder>`) and start again.

#### Who else on a shared Linux host can see the wiki

- **The wiki folder.** A wiki that the container creates has folders of mode 755 and a `config.toml` of
  mode 644, so other accounts on the host can **read** your pages, config and audit data. They cannot
  write, unless they own the folder. To keep them out: `chmod 700 ~/wikis/<name>` (and
  `chmod 600 ~/wikis/.env`).
- **The user id is a number, not a name.** If another person on the host has uid 1000, the default
  container (uid 1000) writes files that belong to them: they can edit the wiki, and
  `sudo chown -R 1000:1000` gives it to them. Use `--user $(id -u):$(id -g)` so the files are yours.
- **Secrets are not in the wiki folder.** With `SYNTHADOC_HOME=/state` they are under
  `/state/auth/<wiki id>/`, in folders only the server's user can open. On a named volume the data
  sits in Docker's own folder, which only root can open; if you bind-mount a host folder on `/state`,
  that folder's permissions decide who can reach it.
- **The port.** Publishing on `127.0.0.1` keeps other machines out, not other accounts on this host.
  With sign-in off, any account here can read the wiki and start jobs through the port. Turn sign-in
  on (`[auth] enforce = true`) if anyone else has an account on the machine.
- **Root and members of the `docker` group** can read everything, because that group can mount any
  folder. Grant it as you would root.

---

### E. Export, Backup, and Restore Paths

The container's only persistent storage is the `/wiki` mount. Any file written
**outside** `/wiki` goes into the container's ephemeral overlay filesystem:
it is invisible to your host, and is permanently lost when the container is
removed (`docker rm`). No error is reported — the command appears to succeed.

The image sets `WORKDIR /wiki`, so **relative paths and the default `.` all
resolve inside `/wiki/`** — which means the safe defaults work without extra flags.

#### Backup

```bash
# Default (--output ".") writes the zip to /wiki/ → visible on host
docker exec history-of-computing synthadoc backup

# Explicit subdirectory — also fine
docker exec history-of-computing synthadoc backup --output /wiki/backups/
```

Avoid absolute host-style paths (`--output ~/backups/`): `~` expands to
`/home/synthadoc/` inside the container, not your home directory on the host.

#### Restore

A backup made inside a container is named `synthadoc-backup-wiki-<date>-<time>.zip`: the container
sees the wiki as `/wiki`, so the file says `wiki`. Restore it into a **new** wiki folder with a
one-off container (nothing needs to be running), then start a container on that folder as in
[Step 4](#step-4--start-the-container). Name the wiki with `--name`; without it the restored folder
is called `wiki`. Restore refuses a folder that already holds a wiki, so it cannot mix old and new files; to extract over one on purpose, stop its container and add `--force`. The backup's files replace the ones with the same name; files that are not in the backup stay. Restore refuses with `--force` while a server is using the folder, which it sees through a lock file the server holds (two containers on one Linux host share it). Docker Desktop's file share may not carry that lock, so stop the container first either way. A restore run as another user (`--user`) can read the lock; if the lock file exists and it still cannot open it, it refuses, and `--skip-server-check` goes past that once you know the server is stopped. A restored file keeps the backup's access: an owner-only `config.toml` stays owner-only.

**Windows:**
```bat
docker run --rm -v "%USERPROFILE%\wikis:/wikis" -v "%USERPROFILE%\Downloads:/backups:ro" chenp/synthadoc:latest synthadoc restore /backups/synthadoc-backup-wiki-20261010-120000.zip --target /wikis --name history-of-computing --port 7070
```

**Linux / macOS:**
```bash
docker run --rm -v ~/wikis:/wikis -v ~/Downloads:/backups:ro chenp/synthadoc:latest \
  synthadoc restore /backups/synthadoc-backup-wiki-20261010-120000.zip \
  --target /wikis --name history-of-computing --port 7070
```

`--port` is the port the wiki had (see its `config.toml`); the restored `config.toml` is rewritten
to it. On a Linux host whose user id is not 1000, add `--user $(id -u):$(id -g)` as in
[File Permissions on Linux Hosts](#d-file-permissions-on-linux-hosts). A backup holds the wiki
folder only: the users and keys are in the `SYNTHADOC_HOME` volume, which you back up and restore
separately. The new wiki then starts with `docker run` exactly as before, with `-v
~/wikis/history-of-computing:/wiki`.

If the wiki had sign-in on (`[auth] enforce = true` in its `config.toml`, which the backup keeps),
start it the way you ran it before: with the restored state volume
(`-v synthadoc-state:/state -e SYNTHADOC_HOME=/state`) so its users and keys are there, and with the
same HTTPS or plain-HTTP setting as before ([Step 6](#step-6--share-it-with-a-team-sign-in-and-https-optional)).
With only the `-v` for the wiki folder the server stops, saying that sign-in is on but it would
listen on `0.0.0.0` over plain HTTP.

A backup made on the host with `synthadoc backup` is restored the same way; its file is named
`synthadoc-backup-<wiki name>-<date>-<time>.zip`.

#### Export (CLI)

For formats that print to stdout (`json`, `llms.txt`, `llms-full.txt`,
`graphml`), redirect on the host side — no path issue:

**Windows:**
```bat
docker exec history-of-computing synthadoc export --format llms.txt > "%USERPROFILE%\wiki-export.txt"
docker exec history-of-computing synthadoc export --format json > "%USERPROFILE%\wiki-export.json"
```

**Linux / macOS:**
```bash
docker exec history-of-computing synthadoc export --format llms.txt > ~/wiki-export.txt
docker exec history-of-computing synthadoc export --format json     > ~/wiki-export.json
```

For **OKF**, the CLI writes a directory tree to `--output`. Use a path inside
`/wiki/` so it lands on the host:

```bash
# Writes to /wiki/exports/<wiki>-okf-<date>/ → visible on host
docker exec history-of-computing synthadoc export --format okf --output /wiki/exports/
```

> **Obsidian plugin OKF export does not have this limitation.** When you
> trigger the export from the Obsidian UI, the plugin fetches the manifest
> from the server and then writes files using **Obsidian's own filesystem API
> on your host machine**. The default path (`~/exports/…`) resolves on your
> host, not inside the container. No special Docker configuration is needed.

---

### F. Security

Sign-in with roles is built in but **off by default**; for localhost-only use that is fine. To share a wiki, turn on `[auth] enforce = true` and use HTTPS: the [authentication handbook](auth-handbook.md) has the steps, with the Docker differences (where keys live, running `synthadoc` commands in the container) shown beside the host ones, and the [threat model](auth-threat-model.md) says what it does and does not protect.

#### Network access

Every command and Compose file here publishes the port as `127.0.0.1:<port>:<port>`, so the server is reachable only from the machine running the container, even though it listens on `0.0.0.0` inside it. Anyone who can reach the port can read and change the wiki, stop the server, and run queries billed to your LLM key.

**Publishing without an address (`<port>:<port>`) exposes it on every interface, IPv4 and IPv6:** to your local network, to everyone on a public Wi-Fi you join, and to the internet if the host has a public address, as a cloud VM does. On Linux, ports Docker publishes also bypass `ufw` rules. Use Docker Engine 28 or later there: earlier versions could let hosts on the same network segment reach a localhost-only port.

**If you created a container from earlier instructions,** it keeps its old mapping until you re-create it. Check it:

```bash
docker port history-of-computing
```

If that shows `0.0.0.0` or `[::]`, remove the container (`docker rm -f history-of-computing`) and run it again with the command in this guide. Your wiki folder is not affected. For Compose, change the `ports` lines in your copy of the file to start with `127.0.0.1:`, then run `docker compose up -d`.

**To reach it from another machine,** do not simply drop the address:

- Put a reverse proxy (nginx, Traefik, Caddy) with TLS and authentication in front of it, and tell Synthadoc the name it is served under (see below), or
- Tunnel over SSH: `ssh -L 7070:127.0.0.1:7070 user@server`, then open `http://127.0.0.1:7070/app/`, or
- Publish on a VPN interface's address only, in place of `127.0.0.1`

Keep whatever you put in front (proxy, SSH or VPN) up to date: it is the part that faces the network.

**Behind a reverse proxy,** set the public name under `[server]` in the wiki's `.synthadoc/config.toml` (new wikis already have an empty `allowed_hosts` line) and restart, otherwise the Web UI's requests are refused as coming from another website:

```toml
[server]
allowed_hosts = ["wiki.example.com"]
```

Synthadoc refuses requests a browser makes for any other website. A server run directly with `synthadoc serve` on its default address also answers only to `127.0.0.1`, `localhost` and the names listed here.

**HTTPS without a proxy.** A server that requires sign-in (`[auth] enforce = true`) can serve HTTPS itself when you have a certificate your clients already trust. Mount the certificate and its key read-only, then name them in the wiki's `.synthadoc/config.toml`. (On Docker Desktop for Windows or macOS a key mounted from the host is refused as readable by everyone: follow [Step 6](#step-6--share-it-with-a-team-sign-in-and-https-optional), which copies the files into a volume.)

```yaml
    volumes:
      - ./certs:/certs:ro
```

```toml
[server]
tls_cert = "/certs/fullchain.pem"   # a chain file is fine
tls_key  = "/certs/privkey.pem"
```

Both paths are absolute, the key has no passphrase, and the key must not be readable by every user (`chmod 400`, owned by uid 1000; a Docker or Compose secret, which mounts at `/run/secrets`, is accepted as is). The server refuses to start with a message that names the fix otherwise. To let clients on other machines connect, publish the port on the address they reach (`0.0.0.0:7070:7070`, or `0.0.0.0:443:7070` for the standard HTTPS port); `allow_plain_http` is not needed, because the server speaks HTTPS itself. Publish on `127.0.0.1:7070:7070` only when a proxy or tunnel on the same host sits in front. The container's health check follows the setting. `synthadoc` commands run inside the container keep working. The certificate is read when the server starts, so restart the container after you renew it.

**`allow_external_paths` and reverse proxies:** do **not** set `allow_external_paths = true` (or `SYNTHADOC_ALLOW_EXTERNAL_PATHS=1`) on any instance reachable through a reverse proxy. When a proxy forwards requests to the container over loopback, every remote caller appears to come from `127.0.0.1`. That made the old IP-based guard ineffective; the flag is now a server-side config key precisely to prevent that. Leave it `false` (the default) on any proxy-fronted deployment. It is only safe to enable on a purely local `synthadoc serve` instance where no proxy or loopback bridge exists between the network and the server process.

**URLs on your host or intranet:** inside a container, `localhost` means the container itself, and a host service reached as `host.docker.internal` (or a LAN address) is a private address that the URL guard refuses by default. If you deliberately ingest from such a URL, set `SYNTHADOC_ALLOW_PRIVATE_URLS=1` in the container environment; cloud-metadata addresses and the ports of your wiki servers stay blocked even then.

**API keys:** always use `--env-file ~/wikis/.env`, never `-e KEY=value` on the command line. Restrict who can read the `.env` file: `chmod 600 ~/wikis/.env` on Linux/macOS; on Windows, keep it under your user profile, which other standard users cannot read.

<a id="v160-synthadoc-home"></a>

<a name="v160-synthadoc-home"></a>

**🆕 v1.6.0 — Per-user state and secrets (`SYNTHADOC_HOME`):** besides the wiki, Synthadoc keeps per-user state under `~/.synthadoc` (inside a container, the container's own throwaway filesystem): the wiki registry, the default wiki, the cross-wiki routing file, global skills, the embedding model cache, and, from v1.6.0, API-key hashes (`auth/<wiki-id>/auth.db`). Set `SYNTHADOC_HOME` to an **absolute path on a mounted volume** so all of it survives a recreated container, for example `-e SYNTHADOC_HOME=/state -v synthadoc-state:/state`. It is optional: without it the container still works, but the registry and, with auth on, the API keys disappear with the container. Treat it as required once authentication is enabled.

**🆕 v1.6.0 — Volume ownership.** The server runs as uid 1000. From the image that ships with this change, `/state` exists and is owned by uid 1000, so a new named volume such as `synthadoc-state` is writable with no extra step (existing volumes keep their content and ownership). Images up to 1.5.7 have no `/state`: a fresh volume is root-owned and the server cannot write to it, so give the volume to uid 1000 once: `docker run --rm --user root -v synthadoc-state:/state chenp/synthadoc:latest chown 1000:1000 /state`. The same applies to a bind-mounted host folder (`sudo chown -R 1000:1000 <folder>`), and to Podman or Kubernetes volumes, which may not copy ownership from the image (Podman 4.9 does copy a new volume's mode; older Podman
and Kubernetes may not). Set it before the process starts; a relative path is refused with a one-line message. `FASTEMBED_CACHE_PATH` still overrides only the model cache.

- **Run key commands as the server's user.** A plain `docker exec <container> synthadoc ...` already is: it runs as the user the container was started with. Naming a different one, such as `--user 0` against a server running as 1001, fails the owner check on the secret folder, by design (rootless Docker is the exception: the server runs as root inside, so `--user 0` is right there).
- **The wiki backup does not include the secret home.** `synthadoc backup` zips the wiki folder only; back up the `SYNTHADOC_HOME` volume separately and deliberately.
- **On Windows hosts the secret folder is readable only by your own account.** SYSTEM and Administrators are removed from its access list on purpose, so backup tools and antivirus scans that run as those accounts cannot read it. Exclude the folder, or run those tools as the same user.

---

### G. Local Build and Test (Windows)

Use this when you want to verify the Dockerfile works before publishing a release.
Building images requires **Docker Desktop** — `wslc` is runtime-only and cannot build.

#### Step 1 — Install Docker Desktop

1. Download from [docs.docker.com/desktop/install/windows-install](https://docs.docker.com/desktop/install/windows-install/)
2. Run the installer — it uses your existing WSL2 backend automatically
3. After install, open a new terminal and verify:

```bat
docker --version
docker buildx version
```

#### Step 2 — Build the image from source

The `Dockerfile` lives at the **repo root** — the top-level `synthadoc/` folder,
not the `docker/` subfolder (which only contains Compose files and examples).
Run the build from that directory:

```bat
REM cd to the repo root first (/d also switches drive letters)
cd /d C:\Users\you\Documents\my_workspace\synthadoc

docker build --no-cache -t synthadoc:local .
```

The trailing `.` tells Docker to use the current directory as the build context
(where it reads the `Dockerfile` and packages source files).

`--no-cache` forces Docker to re-copy the source files on every build. Without it, Docker reuses the cached source layer and your local code changes are silently ignored.

The first build takes a few minutes (downloads `python:3.12-slim` and installs synthadoc). Subsequent builds take roughly the same time because `--no-cache` disables layer reuse.

> **Local vs. production builds:** A local `docker build` installs synthadoc directly from your source tree, so it picks up any unreleased changes. The production CI build passes `--build-arg SYNTHADOC_VERSION=X.Y.Z` to install the exact release from PyPI instead, and it runs only after the PyPI publish workflow completes — so there is no race between the two.

Expected output (Docker BuildKit format):
```
[+] Building XX.Xs (13/13) FINISHED
 ...
 => => naming to docker.io/library/synthadoc:local
 => => unpacking to docker.io/library/synthadoc:local
```

If you see `(N/N) FINISHED` at the top and no `ERROR` lines, the image built successfully.

#### Step 3 — Create a test wiki

You need a wiki on disk for the container to mount. If you already have one, skip this. Otherwise install the built-in demo using the image you just built:

```bat
if not exist "%USERPROFILE%\wikis" mkdir "%USERPROFILE%\wikis"
docker run --rm -v "%USERPROFILE%\wikis:/wikis" synthadoc:local synthadoc install history-of-computing --target /wikis --demo
```

This creates `%USERPROFILE%\wikis\history-of-computing\` pre-populated with demo content, so you have real pages to query straight away.

#### Step 4 — Create a .env file

```bat
notepad "%USERPROFILE%\wikis\.env"
```

Add your key and save (see [API Key Setup](#api-key-setup)):

```bash
# %USERPROFILE%\wikis\.env  (keep outside the wiki folder)
MINIMAX_API_KEY=sk-...
# optional — enables web search ingest
TAVILY_API_KEY=tvly-...
```

Comments must be on their own line: `docker run --env-file` does not strip text after `#` on a value line.

Select the matching provider in `history-of-computing\.synthadoc\config.toml` (Quick Start Step 3).

#### Step 5 — Run the container

```bat
docker run -d --name synthadoc-test -v "%USERPROFILE%\wikis\history-of-computing:/wiki" -p 127.0.0.1:7070:7070 --env-file "%USERPROFILE%\wikis\.env" synthadoc:local
```

Stop any locally running `synthadoc serve` instance for that wiki before starting the container — they both bind the same port.

#### Step 6 — Verify it started

```bat
REM Check the container is running
docker ps

REM Check startup logs
docker logs synthadoc-test

REM Hit the health endpoint (curl ships with Windows 10 and later)
curl http://localhost:7070/health
```

Expected response:
```json
{"status": "ok", ...}
```

#### Step 7 — Run a quick ingest test

```bat
REM Drop a small test file into raw_sources on the host
echo Synthadoc Docker test document.> "%USERPROFILE%\wikis\history-of-computing\raw_sources\docker-test.txt"

REM Ingest it from inside the container (no -w needed, SYNTHADOC_WIKI=/wiki is set)
docker exec synthadoc-test synthadoc ingest raw_sources/docker-test.txt

REM Check the job completed
docker exec synthadoc-test synthadoc jobs list --sort created_at --order desc
```

#### Step 8 — Tear down

```bat
docker stop synthadoc-test
docker rm synthadoc-test
```

The wiki files on the host are untouched — only the container is removed.

#### Step 9 — Rebuild after a source change

When you change the Python source and want to test it in Docker, remove the
old container, rebuild the image from the repo root, then re-run Step 5:

```bat
docker rm -f synthadoc-test
cd /d C:\Users\you\Documents\my_workspace\synthadoc
docker build --no-cache -t synthadoc:local .
```

`--no-cache` is required here: without it, Docker reuses the cached source
layer and your code changes are silently ignored.

---

### H. Troubleshooting

**API key change has no effect after `docker restart`**

`docker restart` reuses the environment captured at `docker run` time — it does not re-read `.env`. After updating `.env`, stop and recreate the container:

**Windows:**
```bat
docker stop history-of-computing
docker rm history-of-computing
docker run -d --name history-of-computing -v "%USERPROFILE%\wikis\history-of-computing:/wiki" -p 127.0.0.1:7070:7070 --env-file "%USERPROFILE%\wikis\.env" chenp/synthadoc:latest
```

**Linux / macOS:**
```bash
docker stop history-of-computing
docker rm history-of-computing
docker run -d \
  --name history-of-computing \
  -v ~/wikis/history-of-computing:/wiki \
  -p 127.0.0.1:7070:7070 \
  --env-file ~/wikis/.env \
  chenp/synthadoc:latest
```


**Container exits immediately**

```bash
docker logs history-of-computing
```

Common causes: `.env` lacks the key for the provider selected in `config.toml` (e.g. `MINIMAX_API_KEY` for `provider = "minimax"`), wiki path does not exist at `/wiki`, or host port already in use (stop any running `synthadoc serve` instance for the same wiki first).

**Permission denied on wiki files**

The container user (uid 1000) cannot write to the mounted directory. See [Appendix D: File Permissions on Linux Hosts](#d-file-permissions-on-linux-hosts).

**Port already in use**

Another process (or a running `synthadoc serve` for this wiki) is already on that port. Stop it first, or install a second wiki on a different port and use `-p 127.0.0.1:7071:7071` for it.

**Web UI or Obsidian cannot connect even though the container is `healthy`**

The `-p` mapping does not match the port the wiki was installed on. Since v1.5.2 the container prints the expected mapping at startup:

```bash
docker logs history-of-computing | head
# Docker: server will listen on port 7080 — make sure your container was started with -p 127.0.0.1:7080:7080
```

Re-create the container with the printed `-p 127.0.0.1:<port>:<port>` (see *Port already in use* above for the command shape). The same release makes the "wiki not installed" hint shown by `docker exec` CLI calls use the wiki's real path and port from `config.toml` as a valid JSON registry entry.

**Cross-wiki chat refuses to run lint, ingest or other actions**

By design (v1.5.2): while the Web UI's cross-wiki (globe) toggle is on, detected operations (lint, re-ingest, resolvers, lifecycle changes) are blocked with an explanatory message instead of running against an arbitrary wiki. Turn the toggle off and ask again.

**Health check shows `unhealthy`**

```bash
docker logs history-of-computing        # check for startup errors
curl http://localhost:7070/health
```

If the server started but `/health` does not respond, the wiki may have failed validation (e.g. corrupted database). Check the logs and try `synthadoc status -w /wiki` inside the container.

**`wslc` or `container` command not found**

- `container`: requires macOS 26 (Tahoe) on Apple Silicon. Not available on Intel Macs or macOS < 26.
- `wslc`: requires WSL 2.9.3+ on Windows 11. Update WSL: `wsl --update`.

**Running the host `synthadoc serve` for a wiki installed via Docker**

When a wiki is created with `docker run --rm … synthadoc install`, the one-off container writes its registry entry inside the container and then exits — the host's `~/.synthadoc/wikis.json` is never touched. If you later want to run `synthadoc serve` directly on the host (without Docker), register the wiki by name on the host first. Starting the server with a path instead of a name is not enough: a wiki that is not in the registry still fails every command that looks it up by name (`status`, `stop`, `use`, `list`, cross-wiki queries).

*Register the wiki by name on the host:*

Open `~/.synthadoc/wikis.json` in a text editor (create it if it does not exist) and add an entry for the wiki. Use the absolute path from your host filesystem and the port set in the wiki's `config.toml`:

```json
{
  "history-of-computing": {
    "path": "/home/yourname/wikis/history-of-computing",
    "port": 7070
  }
}
```

On Windows, use forward slashes: `"C:/Users/yourname/wikis/history-of-computing"`.

After saving, `synthadoc serve -w history-of-computing` works normally on the host. The Docker container is unaffected — it never reads the host registry.

**Switching between Docker serve and host serve**

Stop one before starting the other — both bind the same port.

*Docker → host:*

```bash
docker stop history-of-computing
synthadoc serve -w history-of-computing
```

*Host → Docker:*

```bash
# Stop the host server (Ctrl+C if running in foreground, or:)
synthadoc stop -w history-of-computing
docker start history-of-computing
```

`docker start` resumes the existing named container — no new `docker run` needed.

**Slow file operations on Windows**

Move the wiki folder from the Windows drive into the WSL2 filesystem. See the [Windows performance tip](#windows-11-wsl-293) above.
