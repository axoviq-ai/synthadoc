# synthadoc-sdk

A Python client for a [Synthadoc](https://github.com/axoviq-ai/synthadoc) server. It talks to
the server over HTTPS with an API key, from the same machine or any other. It does not need the
`synthadoc` package; its only dependency is `httpx`. Python 3.11 or later.

This first version covers ingest, refresh, job status and the pages awaiting review.

## Install

    pip install synthadoc-sdk

To use a version that is not on PyPI, install from a tag or commit of the repository:

    pip install "synthadoc-sdk @ git+https://github.com/axoviq-ai/synthadoc.git@<tag>#subdirectory=sdk/python"

## What the server needs

Ask the wiki's administrator for:

- **Sign-in turned on** (`[auth] enforce = true`). The SDK refuses a server without it, because
  such a server does not check keys or roles.
- **HTTPS** (`[server] tls_cert` and `tls_key`). The SDK refuses `http://` addresses.
- **An API key** with the least role that does the job:

      synthadoc key create --name my-app --role contributor --expires 90d -w <wiki>

## Configure

| Variable | Needed | What it is |
|---|---|---|
| `SYNTHADOC_API_KEY` | yes | The API key |
| `SYNTHADOC_CA_CERT` | only for a self-signed or private certificate | Path to the server's `cert.pem`, or to the authority that signed it. Never `key.pem`. |

Keep the key out of your code and your repository.

## Use

```python
from synthadoc_sdk import SynthadocClient, SynthadocError

with SynthadocClient("https://wiki.example.com:7443") as client:
    try:
        client.check_access(needs="write")          # fail early, with a clear reason

        job = client.ingest("https://example.com/policy")
        job = client.wait(job.id, timeout=900)

        if job.succeeded:
            print("waiting for review:", job.pages_staged)
            print("written without review:", job.pages_written_live)
            print("cost in USD:", job.cost_usd)
        else:
            print(job.status, job.error)

        # Later, when that page has changed (server 1.6.1 or later)
        job = client.wait(client.refresh("https://example.com/policy").id)

        for page in client.pages_awaiting_review():
            print(page.slug, page.title, page.replaces_existing)

    except SynthadocError as exc:
        print(exc)
```

The server fetches the URL itself, so it must be able to reach it.

### Two wikis

Each wiki is its own server with its own keys, so use one client for each, and pass `key=` so
that neither picks up the other's:

```python
import os

retail = SynthadocClient("https://wiki.example.com:7443", key=os.environ["RETAIL_WIKI_KEY"])
invest = SynthadocClient("https://wiki.example.com:7444", key=os.environ["INVEST_WIKI_KEY"])
```

`ca_cert=` overrides `SYNTHADOC_CA_CERT` in the same way.

## Reference

| Call | Permission | Returns |
|---|---|---|
| `check_access(needs=None)` | any key | `Access(name, role, scopes)` |
| `ingest(source)` | `write` | `Job`, queued |
| `refresh(url)` | `write` | `Job`, queued |
| `job(job_id)` | `read` | `Job` |
| `wait(job_id, timeout=900, poll=5)` | `read` | `Job`, finished |
| `pages_awaiting_review()` | `write` | list of `ReviewPage` |

Roles hold these permissions: `viewer` has `read`; `contributor` adds `write`; `operator` adds
`operate`; `admin` adds `admin`. A key sees only its own jobs unless it has `operate`.

A `Job` has `id`, `status`, `error`, `done`, `succeeded`, `skipped`, `pages_created`,
`pages_updated`, `pages_staged`, `pages_written_live`, `cost_usd`, and `raw` for everything else
the server sent. A job that failed or was skipped is returned, not raised. `skipped` covers, for
example, a source that has not changed and a domain the server has blocked; `error` says which.

## Errors

All are subclasses of `SynthadocError`. No message contains the key.

| Error | Meaning |
|---|---|
| `ConfigurationError` | No key, an `http://` address, or an unreadable certificate file |
| `ConnectionFailed` | The server cannot be reached, or its certificate is not trusted |
| `AuthNotEnabled` | The server has sign-in turned off |
| `KeyRejected` | The key is wrong, expired or revoked (the server does not say which) |
| `PermissionDenied` | The key's role is too low, or the server refused this request |
| `ServerTooOld` | `refresh()` needs a newer server |
| `JobTimeout` | The job is still running; call `wait(exc.job_id)` again |
| `ApiError` | Any other error answer; `status` holds the HTTP status |

## Licence

AGPL-3.0-or-later.
