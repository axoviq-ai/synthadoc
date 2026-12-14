# Domain Templates

Domain templates give a freshly installed wiki a head start: pre-configured
agent guidelines, a query routing table, domain-specific purpose and index
pages, and 3–4 scaffold pages covering the most common concepts in that field.

Unlike the built-in demo wikis (which contain real ingested content), templates
are **structure-only** starting points. On first install the pages hold concise
descriptions and frontmatter; the substance comes from your own ingested sources.
A `seeds.md` file in each template lists pre-vetted ingest-ready URLs to get
you started quickly.

## Quick install

```bash
# Browse all 30 options
synthadoc templates list

# Install with a domain template
synthadoc install my-finance-wiki --target ~/wikis --template finance/investment

# Optional: override the domain name shown to the AI
synthadoc install my-wiki --target ~/wikis --template real-estate/investment \
  --domain "Acme Property Portfolio"
```

Template installs set `staging_policy = all`, which routes every new ingest to
the `candidates/` review queue regardless of confidence score. Nothing is written
directly to the wiki until you promote it. (The alternative `threshold` policy
stages only pages whose confidence score falls below a configured level —
template installs use `all` so you can review all first-time content before it
becomes part of your knowledge base.)

---

## Adding your own content

A template gives you the structure; your sources give it substance. There are two
ways to bring content in, and you can use both together.

### Option 1 — Ingest web sources (seeds.md)

Open `seeds.md` in your installed wiki. Each template ships with
pre-vetted, copy-paste-ready ingest commands for curated public URLs in
that domain — all checked for accessibility and relevance before release:

```bash
synthadoc ingest "https://www.fdic.gov/regulations/laws/rules/" -w <wiki>
synthadoc ingest "https://www.occ.gov/publications-and-resources/publications/index-publications.html" -w <wiki>
```

The file also lists recommended search topics for each area of the domain.
These are plain-text hints to help you find your own additional sources —
not commands to run directly.

### Option 2 — Ingest your own local documents

Place your files in the `raw_sources/` folder inside the installed wiki directory.
This folder is the conventional home for local documents — the backup command
excludes it with `--no-sources`, and relative paths in ingest commands are resolved
from there automatically.

**Subfolders are supported** — organise files however makes sense for your domain:

```
my-finance-wiki/
├── raw_sources/
│   ├── reports/
│   │   ├── q1-2025-earnings.pdf
│   │   └── q2-2025-earnings.pdf
│   ├── policies/
│   │   └── investment-policy-statement.docx
│   └── market-data.xlsx
└── wiki/
    └── ...
```

Ingest a single file, a subfolder, or everything at once:

```bash
# Single file (vault-relative path — no need for the full absolute path)
synthadoc ingest raw_sources/reports/q1-2025-earnings.pdf -w <wiki>

# All files in a subfolder
synthadoc ingest raw_sources/reports/ --batch -w <wiki>

# Everything in raw_sources/ in one go
synthadoc ingest raw_sources/ --batch -w <wiki>
```

**Supported formats:** `.md`, `.txt`, `.pdf`, `.docx`, `.pptx`, `.xlsx`,
`.csv`, `.png`, `.jpg`, `.jpeg`, `.webp`, `.gif`, `.tiff`

> **AI coding session files (`.jsonl`) use a direct path, not `raw_sources/`.** Session
> transcripts from Claude Code, Codex, or Cursor are ingested by pointing at the file
> explicitly — they are intentionally excluded from `--batch` directory scans to avoid
> accidentally picking up log files or other `.jsonl` artefacts.
> See [Ingest → session files](../../README.md#3-add-your-sources-and-ingest) in the main README.

> **Template files are skipped during batch ingestion.** Any file whose
> name starts with `template-` (in `raw_sources/` or any subfolder) is
> treated as a blank form for you to fill in and copy — it is
> automatically excluded when you run `synthadoc ingest raw_sources/ --batch`.
> Duplicate the file and remove the `template-` prefix when it contains
> real content you want to capture.

Because `staging_policy = all` is active on a fresh template install, every
ingest — whether from a URL or a local file — lands in the `candidates/` queue
for review before it is written to your wiki.

### Reviewing and promoting candidates

After ingesting, review what was staged and decide what to keep.

**CLI**

```bash
# See everything waiting for review
synthadoc candidates list -w <wiki>

# Promote a single page by its slug
synthadoc candidates promote investment-policy-statement -w <wiki>

# Promote everything at once (once you're satisfied with the batch)
synthadoc candidates promote --all -w <wiki>

# Discard a page that doesn't belong in this wiki
synthadoc candidates discard q1-2025-earnings -w <wiki>

# Discard everything and start fresh
synthadoc candidates discard --all -w <wiki>
```

**Obsidian plugin**

Open the command palette and run **"Candidates: review candidate pages..."**.
A modal opens with a paginated table showing every staged page alongside its
confidence badge (`high` / `medium` / `low`). Tick the checkboxes for the
pages you want to act on, then click **Promote Selected** or **Discard Selected**.
The modal also shows the current staging policy and links to the Staging settings
if you want to change it.

**Web UI**

The chat screen shows a "N pages waiting for review" chip above the Ask box
whenever candidates are staged. Click it, or open the **Review** tab directly,
to see every staged page, read its full content and sources, and promote or
discard it — the same action as the CLI and Obsidian plugin above, now in the
browser too.

---

## Scheduled maintenance

Every template install pre-registers two recurring jobs that run automatically
while the server is up:

| Job | Default schedule | What it does |
|---|---|---|
| `lint run` | Weekly, Sunday 2:00 AM | Validates all wiki pages — checks for orphan links, citation presence, and contradictions; promotes clean draft pages to `active` |
| `scaffold` | Weekly, Sunday 3:00 AM | Fills in any missing scaffold stubs for pages that have grown beyond their initial structure |

### Viewing the current schedule

```bash
synthadoc schedule list -w <wiki>
```

The output shows each job's ID, cron expression, next scheduled run, last run
time, and last result — you need the ID to modify or remove a job.

### Changing a schedule

There is no edit-in-place command. The workflow is remove the existing entry,
then add a replacement:

```bash
# 1. Find the job ID
synthadoc schedule list -w <wiki>

# 2. Remove the existing entry
synthadoc schedule remove <id> -w <wiki>

# 3. Add a replacement with your preferred cron expression
#    Example: run lint at 9 AM every weekday instead of Sunday 2 AM
synthadoc schedule add --op "lint run" --cron "0 9 * * 1-5" -w <wiki>

#    Example: run scaffold every Sunday at midnight
synthadoc schedule add --op "scaffold" --cron "0 0 * * 0" -w <wiki>
```

### Disabling a job entirely

Run `schedule list` to get the ID, then `schedule remove <id> -w <wiki>`.
The job will not be recreated automatically — it only returns if you run
`schedule add` again or reinstall the wiki from the template.

### Running a job on demand

```bash
# Trigger lint immediately, outside the schedule
synthadoc schedule run --op "lint run" -w <wiki>

# Trigger scaffold immediately
synthadoc schedule run --op "scaffold" -w <wiki>
```

### Viewing run history

```bash
synthadoc schedule history -w <wiki>        # last 20 runs
synthadoc schedule history -w <wiki> -n 50  # last 50 runs
```

Each row shows the run ID, operation, start time, duration, and status
(`success` / `failed`). Failed runs include the error detail.

### How scaffold updates work

Every template file that scaffold can regenerate contains a
`<!-- synthadoc:scaffold -->` HTML comment that acts as a zone boundary.
The weekly scaffold job never overwrites content you wrote above a marker —
only content below the marker is refreshed with new LLM output.

**`index.md` — single marker**

The marker appears once, below the H1 title. Write your own links, notes, or
introductory text *above* the marker line; scaffold will not touch them on
any future run. Content below the marker (the auto-generated category list)
is regenerated each time.

```markdown
# Index

My pinned links and notes go here — scaffold never touches this.
Any number of paragraphs and links are fine.

<!-- synthadoc:scaffold -->

[[credit-risk]] — ...   ← regenerated each run
[[deposit-products]] — ...
```

**`purpose.md` — one marker per section**

The marker appears once inside each standard `##` section. What happens on a
re-run depends on whether the section heading matches one of the template's
built-in sections (Overview, What Belongs in This Wiki, What Is Out of Scope,
Intended Audience, Primary Use Cases):

| Section heading | Has marker? | What scaffold does |
|---|---|---|
| Standard (matches template) | ✅ | Content **above** marker preserved; content below refreshed |
| Standard (matches template) | ❌ | **Entire section replaced** and marker re-added |
| User-added (not in template) | ❌ | Kept entirely as-is |

So writing above the marker is the safe way to persist your own text within a
standard section. For content you want scaffold to leave completely alone, add
a new `##` section whose heading does not match any template section name —
scaffold identifies user-added sections by the fact that it has no replacement
content for that heading.

```markdown
## Overview

Our internal note: this wiki covers EMEA compliance only.  ← preserved

<!-- synthadoc:scaffold -->

This wiki captures...   ← refreshed each run

## Overview             ← if you deleted the marker, scaffold would
                           replace this entire section on the next run

## My Custom Section    ← heading not in template → kept entirely as-is

Notes only I maintain go here.
```

**In summary:** write your persistent content above the marker in standard
sections. To protect content from scaffold entirely, add a new section with a
heading that does not match any of the five standard section names.

---

## Business

| Template | Domain | Install command |
|---|---|---|
| `product-management` | Product requirements, roadmaps, customer research, and feature specs | `synthadoc install my-prod-mgmt --target ~/wikis --template business/product-management` |
| `marketing` | Campaigns, content strategy, brand guidelines, and channel performance | `synthadoc install my-marketing --target ~/wikis --template business/marketing` |
| `hr-people` | HR policies, org design, job frameworks, and performance management | `synthadoc install my-hr-wiki --target ~/wikis --template business/hr-people` |
| `project-management` | Project tracking, decisions, stakeholder updates, and post-project reviews | `synthadoc install my-projects --target ~/wikis --template business/project-management` |

## Education

| Template | Domain | Install command |
|---|---|---|
| `course-design` | Curriculum development, lesson plans, and learning objectives | `synthadoc install my-courses --target ~/wikis --template education/course-design` |
| `personal-learning` | Study notes, Zettelkasten, book summaries, and learning progress | `synthadoc install my-notes --target ~/wikis --template education/personal-learning` |
| `corporate-training` | Onboarding programs, SOPs, and employee skill development | `synthadoc install my-training --target ~/wikis --template education/corporate-training` |

## Finance

| Template | Domain | Install command |
|---|---|---|
| `investment` | Investment research, portfolio management, M&A analysis | `synthadoc install my-investments --target ~/wikis --template finance/investment` |
| `mortgage` | Loan origination, underwriting, and servicing workflows | `synthadoc install my-mortgage --target ~/wikis --template finance/mortgage` |
| `banking` | Retail and commercial banking operations and products | `synthadoc install my-banking --target ~/wikis --template finance/banking` |
| `accounting` | Financial reporting, audit, and tax compliance | `synthadoc install my-accounting --target ~/wikis --template finance/accounting` |

## Healthcare

| Template | Domain | Install command |
|---|---|---|
| `clinical` | Patient protocols, clinical guidelines, and evidence-based medicine | `synthadoc install my-clinical --target ~/wikis --template healthcare/clinical` |
| `pharmaceutical` | Drug development, regulatory submissions, and clinical trials | `synthadoc install my-pharma --target ~/wikis --template healthcare/pharmaceutical` |
| `public-health` | Epidemiology, population health, and policy research | `synthadoc install my-public-health --target ~/wikis --template healthcare/public-health` |

## Legal

| Template | Domain | Install command |
|---|---|---|
| `legal-ops` | Contracts, case law, legal research, and matter management | `synthadoc install my-legal --target ~/wikis --template legal/legal-ops` |
| `compliance` | Regulatory requirements, audit trails, and risk register | `synthadoc install my-compliance --target ~/wikis --template legal/compliance` |
| `ip-management` | Patents, trademarks, and licensing agreements | `synthadoc install my-ip-wiki --target ~/wikis --template legal/ip-management` |

## Operations

| Template | Domain | Install command |
|---|---|---|
| `manufacturing-qc` | Quality control, defect tracking, process specs, and standards | `synthadoc install my-mfg-wiki --target ~/wikis --template operations/manufacturing-qc` |
| `facility-management` | Equipment maintenance, work orders, and asset tracking | `synthadoc install my-facilities --target ~/wikis --template operations/facility-management` |
| `supply-chain` | Vendor management, logistics, procurement, and inventory | `synthadoc install my-supply-chain --target ~/wikis --template operations/supply-chain` |

## Real Estate

| Template | Domain | Install command |
|---|---|---|
| `investment` | Property underwriting, cap rates, NOI analysis, and portfolio management | `synthadoc install my-re-invest --target ~/wikis --template real-estate/investment` |
| `property-management` | Lease management, tenant relations, maintenance, and work orders | `synthadoc install my-properties --target ~/wikis --template real-estate/property-management` |
| `development` | Construction, permitting, zoning, and contractor management | `synthadoc install my-re-dev --target ~/wikis --template real-estate/development` |

## Research

| Template | Domain | Install command |
|---|---|---|
| `academic` | Academic papers, literature review, hypotheses, and experimental notes | `synthadoc install my-research --target ~/wikis --template research/academic` |
| `science-lab` | Lab protocols, experiments, instrument logs, and findings | `synthadoc install my-lab --target ~/wikis --template research/science-lab` |
| `market-research` | Consumer insights, competitive intelligence, and survey research | `synthadoc install my-market-research --target ~/wikis --template research/market-research` |

## Technology

| Template | Domain | Install command |
|---|---|---|
| `software-dev` | Codebase docs, ADRs, runbooks, and engineering decisions | `synthadoc install my-engineering --target ~/wikis --template technology/software-dev` |
| `devops` | Infrastructure, CI/CD, SRE, and incident management | `synthadoc install my-devops --target ~/wikis --template technology/devops` |
| `ai-ml` | ML research, model tracking, experiments, and benchmarks | `synthadoc install my-ml-wiki --target ~/wikis --template technology/ai-ml` |
| `data-engineering` | Pipelines, data quality, schema registry, and lineage | `synthadoc install my-data-wiki --target ~/wikis --template technology/data-engineering` |

---

## Template structure

Each template folder contains:

| File / folder | Purpose |
|---|---|
| `description.txt` | One-line description shown by `synthadoc templates list` |
| `guidelines.md` | Domain-specific agent guidelines injected into the agent skill files |
| `routing.md` | Query routing table — becomes `ROUTING.md` in the installed wiki root |
| `seeds.md` | Pre-vetted ingest commands for curated public URLs, plus plain-text topic hints for finding additional sources — installed to the wiki root |
| `raw_sources/<subfolder>/template-*.md` | Blank intake forms for the domain's primary document types — installed unchanged; users copy and rename them |
| `wiki/purpose.md` | Domain include/exclude rules for the ingest agent |
| `wiki/index.md` | Pre-linked category index with links to all scaffold pages |
| `wiki/<stub>.md` × 2–4 | Category scaffold pages with frontmatter and a descriptive body |

The agent skill files (`AGENTS.md`, `CLAUDE.md`, `GEMINI.md`) are not stored
in the template directory. They are generated automatically by combining the
template's `guidelines.md` with the standard skill file boilerplate, so
improvements to the boilerplate propagate to all templates without any template
file changes.

---

## Adding a new template

1. Create the template folder. If the category already exists, add only the
   domain subfolder; if it is a new category, create both:
   ```
   synthadoc/templates/<category>/<domain>/
   ```
2. Add the files and folders from the structure table above. The completeness
   test enforces: `description.txt`, `guidelines.md`, `routing.md`, `seeds.md`,
   `wiki/purpose.md`, `wiki/index.md`, and at least two stub pages with valid
   frontmatter (`title`, `status`, `confidence`).
3. Run the completeness test against your new template:
   ```bash
   pytest tests/test_template_completeness.py -k "<domain>" -v
   ```
4. Commit. The template appears in `synthadoc templates list` automatically —
   no registration required.
