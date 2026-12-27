---
title: Synthadoc Ingest Guide
keywords: [ingest, import, pdf, docx, pptx, xlsx, csv, markdown, txt, youtube, jsonl, session, ai session, re-ingest, reingest, reprocess, refresh, force, changed, updated, manifest, rescan, png, jpg]
---

# Synthadoc Ingest Guide

## Everything You Can Ingest

Synthadoc accepts seven categories of input — local files, images, web pages, YouTube videos, AI session transcripts, and web search results:

| Category | Supported formats / how to use |
|---|---|
| **Documents** | `.pdf`, `.docx`, `.pptx`, `.xlsx`, `.csv` |
| **Images** | `.png`, `.jpg`, `.jpeg`, `.webp`, `.gif`, `.tiff` |
| **Text / Markdown** | `.md`, `.txt` |
| **Web pages** | Any `http://` or `https://` URL |
| **YouTube videos** | YouTube URL — transcript is extracted automatically |
| **AI session transcripts** | `.jsonl` — Claude Code, Cursor, and other tool session exports; extracts decisions, code changes, and rationale |
| **Web search** | Intent phrase: `search for: <topic>`, `find on the web: <topic>`, `look up: <topic>`, or `web search: <topic>` |

## Obsidian Plugin and Web UI

**Obsidian:** Open the Command Palette (`Ctrl/Cmd+P`) → **Synthadoc: Ingest…** → select the **All raw_sources** tab to batch-ingest every file in `raw_sources/`, or switch to **Single File** to pick one file. A progress bar appears and the jobs list updates as each file is processed.

**Web UI:** When running `synthadoc web`, type the request directly in chat, for example `ingest https://example.com/article` or `refresh https://example.com/article`. With sign-in on, chat ingests URLs only: add files from the CLI or the Obsidian plugin. Chat does not ingest a whole folder.

> **Note:** AI session transcripts (`.jsonl`) cannot be ingested via the Obsidian plugin or Web UI — they require the CLI (`synthadoc ingest <path>`).

## Basic Ingest Commands

```bash
# Ingest a local file
synthadoc ingest path/to/document.pdf

# Ingest a web page
synthadoc ingest https://example.com/article

# Ingest a YouTube video (transcript extracted automatically)
synthadoc ingest https://www.youtube.com/watch?v=VIDEO_ID

# Web search ingest
synthadoc ingest "search for: history of computing"
```

## Batch and Bulk Ingest

```bash
# Ingest an entire directory of files
synthadoc ingest --batch path/to/folder/

# Ingest from a manifest file (one URL/path per line)
synthadoc ingest --file sources.txt
```

A manifest file can mix file paths, URLs, YouTube links, and intent phrases — one per line.

## Useful Flags

| Flag | Description |
|---|---|
| `--refresh` | A web page changed: stage a new version of the pages built from it |
| `--force` | Ingest again even if unchanged, and write to the live wiki with no review (operator role) |
| `--analyse-only` | Run analysis without writing wiki pages (dry run) |
| `--max-results N` | Limit web search results (default: 20) |
| `-w / --wiki` | Specify wiki name or path |

## Ingest, Refresh or Force?

| You want to | CLI | In chat | What happens to the live wiki | Role |
|---|---|---|---|---|
| Add a source | `synthadoc ingest <source>` | `ingest <url>` | Follows the staging policy. Skipped if already ingested | contributor |
| Update after a web page changed | `synthadoc ingest <url> --refresh` | `refresh <url>` | Unchanged until someone promotes the new version | contributor |
| Ingest again and publish at once | `synthadoc ingest <source> --force` | `force ingest <url>` | Written immediately, with no review | operator |

### Refresh a web page that changed

```bash
synthadoc ingest https://example.com/article --refresh
```

- If the text has not changed, the job is skipped as `unchanged`.
- Otherwise a new version of each page that lists the URL waits in Review, whatever the staging policy. Promote or discard it there (operator role).
- A page with only this source is rebuilt; a page with several sources is revised. Hand edits and links in the text can be lost, so read the new version before promoting.
- Refresh takes a URL only, and cannot be combined with `--force`. Local files have no refresh.

### Force a source to be ingested again

```bash
synthadoc ingest --force path/to/document.pdf
synthadoc ingest --force https://example.com/updated-article
```

Use `--force` to reprocess a source you are sure about, or a changed local file. It skips the duplicate check and publishes directly, so it needs the operator role when sign-in is on. For a changed web page, prefer `--refresh`.

`re-ingest the <name> page` in chat is a separate command. It always forces, even though you do not type "force": it re-ingests that page's source, writes to the live page with no review, and runs lint (operator role). To check a changed web page first, use `refresh <url>`.

## Scheduled Ingest

Use the `schedule` command to run ingest automatically on a recurring basis:

```bash
synthadoc schedule add --cron "0 6 * * *" ingest --batch sources/
```

See `synthadoc schedule --help` for full options. A scheduled ingest cannot use `--refresh`.
