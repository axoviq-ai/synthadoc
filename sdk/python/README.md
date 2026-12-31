# synthadoc-sdk

> **Beta.** Introduced in Synthadoc 1.6.1. Names and behaviour may still change before a stable
> release; pin the version you test against.

`synthadoc-sdk` connects other applications to
[Synthadoc](https://github.com/axoviq-ai/synthadoc). Use it when your program needs to add
sources to a wiki or ask it questions, from the same machine or any other. It has one
dependency, `httpx`; the `synthadoc` package is not needed.

**The server must have both authentication and HTTPS turned on** before your application can
connect with an API key. The SDK refuses the connection otherwise:

| If the server | The SDK |
|---|---|
| has no TLS (the URL is `http://`) | raises `ConfigurationError` and sends nothing |
| has sign-in off (`[auth] enforce = false`, the default) | raises `AuthNotEnabled` |

[Prepare the server](#prepare-the-server) shows how to turn both on.

## Use cases

| Your application | What it calls | Key role |
|---|---|---|
| A help desk or chat assistant that answers staff questions from the wiki and shows which pages it used | `query()` | `viewer` |
| A publisher that sends a website's pages into a wiki, such as a product or policy site | `ingest()`, `wait()` | `contributor` |
| A nightly job that picks up changes to pages already in the wiki | `refresh()`, `wait()` | `contributor` |
| A release pipeline that adds each published document to the team's wiki | `ingest()` | `contributor` |
| A reminder that tells reviewers when pages are waiting | `pages_awaiting_review()` | `contributor` |

For example, a nightly refresh:

```python
from synthadoc_sdk import SynthadocClient

with SynthadocClient("https://wiki.example.com:7443") as client:
    for url in ["https://example.com/policy", "https://example.com/rates"]:
        job = client.wait(client.refresh(url).id)
        print(url, job.status, job.pages_staged)
```

**Contents:** [Use cases](#use-cases) · [Requirements](#requirements) · [Install](#install) ·
[Prepare the server](#prepare-the-server) · [Configure](#configure) ·
[Quick start](#quick-start) · [Ask questions](#ask-questions) · [Add sources](#add-sources) ·
[Review](#review) · [Several wikis](#several-wikis) · [API reference](#api-reference) ·
[Errors](#errors) · [Behaviour](#behaviour) · [Troubleshooting](#troubleshooting) ·
[Not covered yet](#not-covered-yet)

## Requirements

| | |
|---|---|
| Python | 3.11 or later |
| Synthadoc server | 1.6.0 or later; `refresh()` needs 1.6.1 or later |
| Network | The client reaches the server over HTTPS. The server, not the client, fetches the URLs you ingest. |

## Install

    pip install synthadoc-sdk

The SDK has the same version number as the Synthadoc release it came with.

## Prepare the server

An administrator does this once, on the server's machine. The
[authentication handbook](https://github.com/axoviq-ai/synthadoc/blob/main/docs/auth-handbook.md)
explains each step.

1. Create the first admin, before turning sign-in on:

       synthadoc user add --name <you> --role admin -w <wiki>

2. Get a certificate. For a public host name, use one from a certificate authority. Otherwise
   make a self-signed one that lists every name and address clients will use:

       openssl req -x509 -newkey rsa:2048 -nodes -days 365 -keyout key.pem -out cert.pem \
         -subj "/CN=<host name>" -addext "subjectAltName=DNS:<host name>,IP:<address>"
       chmod 600 key.pem

   Replace `<host name>` and `<address>` with real values.

   | Clients connect from | `<host name>` | `<address>` | Client URL |
   |---|---|---|---|
   | The server's own machine | `localhost` | `127.0.0.1` | `https://localhost:7443` |
   | Other machines | the server's DNS name, such as `wiki.example.com` (`hostname -f` often shows it) | the server's IP address on your network, such as `192.168.1.20` | `https://wiki.example.com:7443` |

   For a test on one machine:

       openssl req -x509 -newkey rsa:2048 -nodes -days 365 -keyout key.pem -out cert.pem \
         -subj "/CN=localhost" -addext "subjectAltName=DNS:localhost,IP:127.0.0.1"

   The address in the client's URL must be one the certificate lists. `DNS:` takes names and
   `IP:` takes numeric addresses; list several by separating them with commas. Use your wiki's
   port in the URL.

3. In `<wiki folder>/.synthadoc/config.toml`, set these in the sections that are already there:

   - `[auth]`: `enforce = true`
   - `[server]`: `tls_cert` and `tls_key` (absolute paths), and `host = "0.0.0.0"` if other
     machines connect
   - `[ingest]`: `staging_policy = "all"` if new pages should wait for review

4. Restart the server, then create a key with the least role that does the job:

       synthadoc key create --name my-app --role contributor --expires 90d -w <wiki>

Give the client the key, and `cert.pem` if the certificate is self-signed. `key.pem` never
leaves the server.

### Which role

| Role | Permissions | Enough for |
|---|---|---|
| `viewer` | `read` | `query()` |
| `contributor` | `read`, `write` | also `ingest()`, `refresh()`, `pages_awaiting_review()` |
| `operator` | `read`, `write`, `operate` | also `ingest(force=True)`, and seeing other keys' jobs |
| `admin` | all | nothing more in this SDK; do not give it to an application |

## Configure

| Setting | Environment variable | Argument |
|---|---|---|
| Server address | none | `url` |
| API key (required) | `SYNTHADOC_API_KEY` | `key=` |
| Certificate to trust (self-signed or private authority only) | `SYNTHADOC_CA_CERT` | `ca_cert=` |
| Seconds allowed for each request (default 60) | none | `timeout=` |

An argument overrides its variable. Keep the key out of your code and your repository.

```bash
export SYNTHADOC_API_KEY="..."                  # from your secret store
export SYNTHADOC_CA_CERT=/etc/my-app/cert.pem   # only if self-signed
```

## Quick start

```python
from synthadoc_sdk import SynthadocClient, SynthadocError

with SynthadocClient("https://wiki.example.com:7443") as client:   # connect to the wiki domain server
    try:
        client.check_access(needs="write")                  # fail early, with a clear reason

        job = client.ingest("https://example.com/policy")   # ingest a URL
        job = client.wait(job.id)                           # wait until the job is done

        if job.succeeded:
            print("waiting for review:", job.pages_staged)
            print("written without review:", job.pages_written_live)
            print("cost in USD:", job.cost_usd)
        else:
            print(job.status, job.error)
    except SynthadocError as exc:
        print(exc)
```

## Ask questions

```python
answer = client.query("What is the policy rate?")
print(answer.answer)
print("from:", answer.citations)            # slugs of the pages used
if answer.knowledge_gap:
    print("not well covered; try:", answer.suggested_searches)

answer = client.query("Summarise the last decision", timeout_seconds=120, no_cache=True)
```

Before you show an answer to your users:

- **Page markers:** the text names its pages inline as `[[page-slug]]`. Synthadoc's web UI turns
  these into links; your application gets them as plain text. Take the page list from
  `answer.citations`, and turn the markers into your own links or remove them.
- **Knowledge gaps:** when the wiki does not cover a question well, `answer.knowledge_gap` is
  true and the text may rest on the model's general knowledge, not on your wiki. Check it, and
  say so to the user or leave the answer out.

> **If your application passes on what its users type, give it a viewer key.** The server reads
> some phrasings as commands. A question such as "ingest https://example.com/x" queues that
> ingest when the key's role allows it, and `answer.answer` then reports what was done.

## Add sources

Ingesting is a job: the call returns at once and the server does the work.

```python
job = client.ingest("https://example.com/policy")       # queued
job = client.wait(job.id, timeout=900, poll=5)          # finished, however it finished
```

To check on many jobs without blocking, call `client.job(job_id)` and read `job.done`.

### Options

Name each option you want; anything left out takes the server's own setting.

```python
client.ingest(url, max_source_chars=35_326)             # read at most this much
client.ingest("search for: rate decisions", max_results=5)
client.ingest(url, force=True, max_source_chars=35_326) # operator key; NO review
```

| Option | On | Meaning |
|---|---|---|
| `force` | `ingest` | Skip the duplicate check and write straight to the wiki, with no review. Needs `operate`. |
| `max_results` | `ingest` | The most results a web search source may bring in |
| `max_source_chars` | `ingest`, `refresh` | The most characters of the source that are read |

### When a page changes

Ingesting a URL again does not update its pages: the server skips an unchanged source and does
not rewrite existing text. Use `refresh()`, which stages a new version for review.

```python
job = client.wait(client.refresh("https://example.com/policy").id)
if job.skipped:
    print(job.error)                        # for example: the source has not changed
else:
    print("review:", job.pages_staged)
```

## Review

```python
for page in client.pages_awaiting_review():
    print(page.slug, page.title, page.replaces_existing)
```

An operator promotes or discards pages in Synthadoc's web UI or CLI.

## Several wikis

Each wiki is its own server with its own keys, so use one client for each, and pass `key=` so
that neither picks up the other's:

```python
import os

retail = SynthadocClient("https://wiki.example.com:7443", key=os.environ["RETAIL_WIKI_KEY"])
invest = SynthadocClient("https://wiki.example.com:7444", key=os.environ["INVEST_WIKI_KEY"])

with retail, invest:
    retail.ingest("https://example.com/banking/accounts")
    invest.ingest("https://example.com/invest/funds")
```

## API reference

Everything is imported from `synthadoc_sdk`. Options after `*` must be named.

### SynthadocClient

`SynthadocClient(url, *, key=None, ca_cert=None, timeout=60)`

| Method | Permission | Returns |
|---|---|---|
| `check_access(needs=None)` | any key | `Access` |
| `query(question, *, timeout_seconds=60, no_cache=False)` | `read` | `Answer` |
| `ingest(source, *, force=False, max_results=None, max_source_chars=None)` | `write` (`operate` with `force`) | `Job` |
| `refresh(url, *, max_source_chars=None)` | `write` | `Job` |
| `job(job_id)` | `read` | `Job` |
| `wait(job_id, *, timeout=900, poll=5)` | `read` | `Job` |
| `pages_awaiting_review()` | `write` | `list[ReviewPage]` |
| `close()` | none | nothing |

### Access

| Field | Type | Meaning |
|---|---|---|
| `name` | `str` | The key's name |
| `role` | `str` or `None` | The key's role |
| `scopes` | `frozenset[str]` | The permissions it holds |

### Answer

| Field | Type | Meaning |
|---|---|---|
| `answer` | `str` | The answer |
| `citations` | `list[str]` | Pages it rests on |
| `knowledge_gap` | `bool` | The wiki does not cover the question well |
| `suggested_searches` | `list[str]` | Searches that might fill the gap |
| `routing_warning` | `str` | Set when the server searched beyond the expected pages |
| `raw` | `dict` | Everything the server sent |

### Job

| Field | Type | Meaning |
|---|---|---|
| `id` | `str` | The job's id |
| `status` | `str` | A `JobStatus` value |
| `error` | `str` | Why it failed or was skipped |
| `done` | `bool` | Finished, however it finished. A state this SDK version does not know counts as unfinished |
| `succeeded` | `bool` | Completed |
| `skipped` | `bool` | Not run on purpose: unchanged source, blocked domain and the like; see `error` |
| `pages_created`, `pages_updated` | `list[str]` | Pages written, staged or live |
| `pages_staged` | `list[str]` | Pages waiting for review |
| `pages_written_live` | `list[str]` | Pages written without review |
| `cost_usd` | `float` | Cost of the job's model calls |
| `raw` | `dict` | Everything the server sent |

`ingest()` and `refresh()` return a job that has only its `id` and a pending status.

### JobStatus

`PENDING`, `IN_PROGRESS`, `COMPLETED`, `FAILED`, `DEAD` (failed for good), `SKIPPED`,
`CANCELLED`.

### ReviewPage

| Field | Type | Meaning |
|---|---|---|
| `slug` | `str` | The page's name |
| `title` | `str` | Its title |
| `confidence` | `str` | Recorded confidence |
| `created` | `str` | When it was created |
| `replaces_existing` | `bool` | Promoting it replaces a live page |

## Errors

Every error is a subclass of `SynthadocError`, and no message contains the key.

| Error | Meaning | What to do |
|---|---|---|
| `ConfigurationError` | No key, not `https://`, unreadable certificate file, or a bad argument | Fix the setting named in the message |
| `ConnectionFailed` | The server cannot be reached, or its certificate is not trusted | Check the address; for a self-signed certificate set `SYNTHADOC_CA_CERT`; behind a proxy, see Troubleshooting |
| `ResponseTimeout` | The server did not answer in time; it may still act on the request | Raise `timeout=`, or `timeout_seconds=` for a query. Check before sending an ingest again |
| `AuthNotEnabled` | The server has sign-in off | Ask the administrator to set `[auth] enforce = true` |
| `KeyRejected` | The key is wrong, expired or revoked (the server does not say which) | Get a new key |
| `PermissionDenied` | The role is too low, or the server refused the request | Read the message; use a key with the role it names |
| `ServerTooOld` | The server lacks the feature | Upgrade the server |
| `JobTimeout` | The job is still running (`job_id`) | Call `wait(exc.job_id)` again |
| `ApiError` | Any other error answer (`status`) | Read the message |

A job that fails is not an error: check `job.succeeded`.

## Behaviour

- **First call:** before anything else, the client asks `/auth/me` whether sign-in is on and
  what the key may do. It remembers the answer; call `check_access()` to ask again.
- **Permissions:** the client checks them to give a clear message. The server enforces them.
- **Retries:** only `ingest()` and `refresh()` retry, up to five times, when the server's job
  queue is full. A query is never repeated, because it would spend model calls again.
- **Timeouts:** `query()` waits 30 seconds longer than `timeout_seconds` for the reply. A late
  reply raises `ResponseTimeout`.
- **Server version:** `refresh()` asks for it until the server is new enough, then remembers.
- **Threads:** use one client for each thread. There is no `async` client yet.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| `CERTIFICATE_VERIFY_FAILED` | Self-signed certificate not given to the client, or the address is not one the certificate lists. With `ca_cert=` already set, the address is the cause: use a DNS name or IP address the certificate lists |
| Cannot connect, `Connection reset by peer`, and `HTTPS_PROXY` is set | The client follows the proxy variables, so the call went to the proxy. Add the wiki's host to `NO_PROXY` |
| Cannot connect from another machine | The server listens on `127.0.0.1` only; see `[server] host` |
| `KeyRejected` with a key that worked before | It expired or was revoked, or belongs to another wiki |
| A job stays `pending` | The server is busy with earlier jobs, or is not running its worker |
| A job is `skipped` | Unchanged source or blocked domain; read `job.error` |

## Not covered yet

Promoting or discarding pages, lint and scaffold, streaming answers, conversation sessions,
queries across wikis, and an `async` client. Use Synthadoc's web UI, CLI or
[HTTP API](https://github.com/axoviq-ai/synthadoc/blob/main/docs/design.md) for these.

## Licence

AGPL-3.0-or-later.
