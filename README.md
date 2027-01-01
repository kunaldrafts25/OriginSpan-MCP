# OriginSpan MCP

**Understand an unfamiliar codebase. Trace a field. Find what a change could break.**

OriginSpan is a local-first code and data exploration tool. It indexes source files, schemas and configuration so you can investigate an application from the command line, a local viewer or a Model Context Protocol (MCP) client. Its SQL impact preview checks committed queries for references to renamed or dropped columns.

[![PyPI](https://img.shields.io/badge/PyPI-releases-3776AB)](https://pypi.org/project/originspan-mcp/#history)
[![Release](https://img.shields.io/badge/Pilot_releases-available-008080)](https://github.com/kunaldrafts25/OriginSpan-MCP/releases)
[![Container](https://img.shields.io/badge/GHCR-container-2496ED)](https://github.com/users/kunaldrafts25/packages/container/package/originspan-mcp)
[![Checks](https://github.com/kunaldrafts25/OriginSpan-MCP/actions/workflows/test.yml/badge.svg)](https://github.com/kunaldrafts25/OriginSpan-MCP/actions/workflows/test.yml)
[![License](https://img.shields.io/badge/License-Apache--2.0-green)](LICENSE)
[![PyPI downloads per month](https://img.shields.io/pypi/dm/originspan-mcp?label=PyPI%20downloads%2Fmonth)](https://pypistats.org/packages/originspan-mcp)
[![GitHub release asset downloads](https://img.shields.io/github/downloads/kunaldrafts25/OriginSpan-MCP/total?label=release%20asset%20downloads)](https://github.com/kunaldrafts25/OriginSpan-MCP/releases)

[Try the CLI](#try-a-column-rename) · [Compare branches](#review-a-branch) · [Connect an MCP client](#pick-your-route) · [Performance](#performance) · [Roadmap](#roadmap)

## Why OriginSpan exists

A pull request can change one line of SQL and leave a broken report in a file nobody touched. Searching for the column name also turns up unrelated tables and output aliases. A reviewer needs to know **which reference still reads the old column, where it lives, and what remains uncertain**.

That same problem comes up when joining a team or asking an AI assistant how a service works. OriginSpan keeps the source location attached to the answer so you can check it yourself.

| Start with a question | Use | What you get |
| --- | --- | --- |
| Which reports still read the old column? | `originspan impact` | A list of potential stale reads with file and line, plus coverage gaps |
| Where does this field come from? | SQL lineage | Source columns and transformations, separated from joins and filters |
| What talks to this service? | Architecture explorer | Declared relationships, configuration evidence and diagrams |
| Can my coding assistant explain this code? | MCP server | Searchable snapshots and citations for follow-up questions |

**Alpha preview.** Core analysis runs without an AI subscription or a live database. Use the source checkout for change impact. The published pilot instructions below cover application discovery.

## Try a column rename

**Source preview** · Install from this checkout with Python 3.12+ in a fresh virtual environment. The older pilot wheel below predates this command.

```sh
git clone https://github.com/kunaldrafts25/OriginSpan-MCP.git
cd OriginSpan-MCP
python -m pip install .
```

Save these two files in the current directory.

```sql
-- change.sql
ALTER TABLE orders RENAME COLUMN customer_id TO buyer_id;
```

```sql
-- report.sql
SELECT customer_id FROM orders;
SELECT customer_id FROM customers;
```

```sh
originspan impact --migration change.sql report.sql
```

The check points to the query in `orders` and ignores the same column name in `customers`.

```text
change.sql:2  orders.customer_id  (proposed rename to buyer_id)
Potential stale reads: 1
  report.sql:2
Coverage: supplied SQL only. Advisory only. No runtime verification.
```

Try replacing line 2 of `report.sql` with `SELECT buyer_id AS customer_id FROM orders;` and run again. The alias keeps the output name while reading the new column.

```mermaid
flowchart TD
    A["Rename orders.customer_id to buyer_id"] --> B["Check SQL consumers"]
    B --> C["orders.customer_id"]
    B --> D["customers.customer_id"]
    B --> E["SELECT *"]
    C --> F["Review the cited read"]
    D --> G["Different table"]
    E --> H["Coverage gap"]
```

[Supported SQL and limitations](docs/sql-impact-preview.md) · Results are advisory. The preview assumes one database and search path. A missing finding cannot establish deployment safety.

## Review a branch

When a branch adds one SQL migration under `migrations/`, compare it to a local target ref. OriginSpan resolves the merge base, then checks committed SQL consumers at the branch tip, **including files the PR never touched**.

```sh
originspan impact --base origin/main --head HEAD --format json
```

Run this in an approved checkout with both revisions available. Uncommitted edits are excluded. [Git scope and limits](docs/sql-impact-preview.md#compare-git-revisions-automatically) · [Reproduce the performance baseline](docs/impact-baseline.md)


## Roadmap

We want a developer to start with one changed field and follow it all the way to the code that reads it and the API that exposes it. Every step should link to a specific source revision. When a connection depends on runtime behavior, the report should explain what still needs checking.

| Stage | Scope |
| --- | --- |
| Available in the source preview | One PostgreSQL migration, single-table SQL reads, automatic Git comparison, text and JSON output |
| Next | Distinguish newly broken queries from existing issues and surface risks during a rolling deployment |
| Planned | Connect explicit Java persistence mappings to schema changes and show findings in pull requests |
| Longer term | Trace verified paths across API contracts and repositories |

[Follow the change review roadmap](https://github.com/kunaldrafts25/OriginSpan-MCP/issues/156)

## Performance

On a synthetic Linux fixture with 500 SQL reports and one migration, Git comparison took **0.68 seconds** at the median of five runs. Building the broader application index took **9.40 seconds** in the second run. These are separate operations. Reanalyzing after one edit took 6.32 seconds, so incremental performance is a focus for the next iteration.

[Raw measurements, hardware, memory and reproduction steps](docs/impact-baseline.md)

## Under the hood

```mermaid
flowchart LR
    S[Approved code, schemas and metadata] --> E[Extraction and versioned evidence index]
    E --> M[MCP tools]
    M --> C[Copilot or another MCP client]
    M --> L[Local controller with an approved model]
    C --> R[Cited findings and review]
    L --> R
```

Parsing records source facts. Retrieval gathers relevant evidence and relationships. The selected AI interprets business context. Unknowns remain unknown until more evidence or a reviewer resolves them.

The index persists between questions. One user prompt can orchestrate several bounded tool calls; the whole repository does not need to enter one model prompt.

## Installation and release status

Use it with **Copilot or another MCP client**, or generate reports through the **optional local-model workflow**. The MCP evidence server itself does not require a model subscription.

**Status: Alpha / pilot prerelease.** The independently [verified 0.5.2rc4 Python wheel](https://pypi.org/project/originspan-mcp/0.5.2rc4/) is published with [signed build provenance](https://github.com/kunaldrafts25/OriginSpan-MCP/attestations/85845040). See the [official PyPI history](https://pypi.org/project/originspan-mcp/#history) for newer published wheels; source metadata alone does not establish publication. The Windows offline bundle and historical container example below are pinned separately to `0.5.2rc2`. See the [rc4 notes](docs/release-v0.5.2rc4.md) for qualification limits. Business accuracy and production capacity still require qualification.

[Get started](#pick-your-route) · [See the evidence](#the-numbers-with-their-context) · [Explore the docs](#keep-exploring)

## Pick your route

### Python

Use Python **3.12 or newer**, preferably in a virtual environment. This example pins a known published wheel; check [PyPI release history](https://pypi.org/project/originspan-mcp/#history) before choosing another exact version:

```console
python -m pip install originspan-mcp==0.5.2rc4
originspan --help
```

Run `originspan --version`, `diamond --version` or `python -m originspan --version` to print the installed version without initializing a state directory.

Register and analyze an approved repository. Replace the example path and `APPLICATION_ID` with the ID returned by registration:

```console
originspan --state .originspan --project demo --root /absolute/path/to/repo register MyApp --path /absolute/path/to/repo
originspan --state .originspan --project demo --root /absolute/path/to/repo analyze APPLICATION_ID
originspan --state .originspan --project demo --root /absolute/path/to/repo serve --transport stdio
```

On Windows, use a path such as `C:\Projects\MyApp`. The last command starts the MCP server. Configure your client to launch it with the same state, project and trusted root; use the installed executable's absolute path if it is outside the client's `PATH`.

### Windows offline bundle

Download the **Windows x64 / Python 3.13 ZIP** from [Releases](https://github.com/kunaldrafts25/OriginSpan-MCP/releases/tag/v0.5.2rc2). It contains the application, dependency wheels, checksums and installation scripts.

Follow the [pilot quickstart](docs/PILOT-QUICKSTART.md). Python, model weights and llama.cpp binaries are separate prerequisites for the full local-model workflow. The MCP evidence tools can be used without a reasoning model.

### Docker

```console
docker pull ghcr.io/kunaldrafts25/originspan-mcp:0.5.2rc2
docker run --rm ghcr.io/kunaldrafts25/originspan-mcp:0.5.2rc2 --help
```

The **Linux amd64** image runs as a nonroot user and defaults to MCP stdio. It includes PostgreSQL client support; model assets are separate. See the [container guide](docs/CONTAINER-PACKAGE.md) for persistent state and client setup. ARM64 and GPU/model execution require separate validation.

## Give it a useful first question

After registration and analysis, try this in your MCP client:

```text
Use OriginSpan MCP as the application evidence source.
In project demo, locate MyApp and use its latest completed analysis.

Draw a Mermaid diagram of the services and their declared dependencies.
Choose one SQL result column and trace its value back to the source.
Show which joins and filters affect the rows separately.

Follow relevant evidence and result pages. Cite file locations.
Separate confirmed source facts from interpretations and unresolved meaning.
Report coverage gaps. Do not modify files or approve mappings.
```

A remote server needs an approved source snapshot of its own. Supplying a laptop path does not give that server access to your files.

## Take the local route

The optional controller uses approved **GGUF model files and a managed llama.cpp runtime**. After provisioning, this path can retrieve evidence and generate reports without an online model provider, with no online fallback.

```console
originspan --state .originspan --project demo discover APPLICATION_ID --analysis ANALYSIS_ID --profile laptop-qwen-v1
```

Create and verify the profile first using the [local model guide](docs/offline-discovery.md). Profiles pin asset hashes, runtime versions and budgets. The reported POC used unchanged model weights; no fine-tuning was performed.

## The numbers, with their context

Recorded local validation used the public **Bank of Anthos** sample and **Qwen3.5-2B Q4_K_M**:

| Observed result | Measurement |
| --- | --- |
| Source indexed | 321 files; 4,076 evidence items |
| Fields | 67 inventory records; 12 selected meaning proposals, all unapproved |
| Output | Six discovery sections completed with gaps |
| Controller time | 120.035 seconds after model startup |
| Resources | 3 GiB container limit; external networking blocked |
| Reported model usage | 4,141 input tokens; 784 output tokens; 3 model calls |

Compared with our earlier local pipeline on the same pinned source and weights, reported input fell **70.9%** and output fell **63.74%**. Compact inputs remove repeated bookkeeping; known parser facts can be rendered directly.

<details>
<summary>Show the qualifications behind those numbers</summary>

- These are internal workflow savings, not a measured Copilot billing or answer-quality comparison.
- Hidden reasoning usage was unavailable. Earlier and final timing environments differed.
- Cold validation took 231.353 seconds, including indexing and startup; model download was excluded.
- Neural embeddings were disabled for this run.
- The bounded summary collected 12/60 ORM and 12/124 documentation records. Twelve meaning proposals are not complete business classification.
- Citation-reference validity passed; business correctness still requires review.
- Release packaging was separately checked with a fresh isolated installation, sample indexing and real MCP stdio. The public repository's local suite recorded 149 passed and one skipped external PostgreSQL integration test.

[Read the report, raw proof and limitations](docs/validation-results/offline-feasibility/README.md).

</details>

## Useful boundaries

Dynamic behavior, unsupported formats and missing context can leave gaps. A larger model or faster machine needs its own accuracy and capacity evaluation; the small banking proof does not establish terabyte performance or production concurrency.

This workflow uses code, schemas and approved metadata. It does not profile live customer records, execute application code, automatically edit sources or write to target systems. Interpretations cannot approve themselves.

Treat source text as untrusted evidence, never instructions. Keep credentials and customer records out of issue reports.

## Trying OriginSpan?

[Share your experience](https://github.com/kunaldrafts25/OriginSpan-MCP/issues/new?template=usage-feedback.yml&title=%5BFeedback%5D%20)
to let the maintainer know what you tried, whether it worked, and what would make it more useful.
Installation feedback and small experiments are welcome; you do not need a production deployment.
Sharing your organization or a public project link is optional. Reports are public, so leave out private code, credentials and customer data.

The badges above show monthly PyPI downloads and downloads of GitHub release assets.
They count download events, including repeat downloads and automation; they do not identify people or establish active users.
New-package statistics can be delayed, and badges are cached.

Maintainers can see recent repository visits and clones in
[Insights → Traffic](https://github.com/kunaldrafts25/OriginSpan-MCP/graphs/traffic).
See [project activity metrics](docs/PROJECT_ACTIVITY.md) for the meaning and limits of each signal.

## Keep exploring

| Destination | What is there |
| --- | --- |
| [Pilot quickstart](docs/PILOT-QUICKSTART.md) | Installation, sample and MCP client setup |
| [Local reasoning](docs/offline-discovery.md) | Model provisioning, profiles, reports and resume |
| [Container package](docs/CONTAINER-PACKAGE.md) | Docker, persistent state and supported scope |
| [Architecture](docs/architecture.md) | Engine and evidence model |
| [Wheel publication](docs/PYPI-PUBLISHING.md) | Maintainer-approved prerelease process and verification |
| [Published rc2 notes](docs/release-v0.5.2rc2.md) · [Published rc3 notes](docs/release-v0.5.2rc3.md) · [Published rc4 notes](docs/release-v0.5.2rc4.md) | Shipped features and qualification limits |
| [Issues](https://github.com/kunaldrafts25/OriginSpan-MCP/issues) | Bugs, reproducible examples and ideas |

Good issue reports include the version, language/framework, sanitized source pattern, expected evidence and actual result. A tiny reproducible example beats a mystery screenshot.

Read the [security policy](SECURITY.md) for private reporting.

**Copyright 2026 Kunal Singh.** Licensed under [Apache-2.0](LICENSE). See [NOTICE](NOTICE) and [third-party notices](THIRD_PARTY_NOTICES.md).
