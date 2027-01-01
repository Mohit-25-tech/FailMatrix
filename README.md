<p align="center">
  <img src="https://raw.githubusercontent.com/Mohit-25-tech/FailMatrix/main/docs/assets/banner.svg" alt="FailMatrix — Local, read-only GitHub Actions CI failure diagnostics" width="100%" />
</p>

<p align="center">
  <a href="https://pypi.org/project/failmatrix/"><img src="https://img.shields.io/pypi/v/failmatrix?color=6366F1&amp;label=PyPI&amp;style=flat-square" alt="PyPI version" /></a>
  <a href="https://pypi.org/project/failmatrix/"><img src="https://img.shields.io/pypi/pyversions/failmatrix?color=4F46E5&amp;label=Python&amp;style=flat-square" alt="Python versions" /></a>
  <a href="https://github.com/Mohit-25-tech/FailMatrix/actions/workflows/ci.yml"><img src="https://github.com/Mohit-25-tech/FailMatrix/actions/workflows/ci.yml/badge.svg" alt="CI status" /></a>
  <a href="https://github.com/Mohit-25-tech/FailMatrix/actions/workflows/codeql.yml"><img src="https://github.com/Mohit-25-tech/FailMatrix/actions/workflows/codeql.yml/badge.svg" alt="CodeQL status" /></a>
  <a href="https://github.com/Mohit-25-tech/FailMatrix/blob/main/LICENSE"><img src="https://img.shields.io/github/license/Mohit-25-tech/FailMatrix?color=7C3AED&amp;label=License&amp;style=flat-square" alt="Apache 2.0 License" /></a>
  <a href="https://pypistats.org/packages/failmatrix"><img src="https://img.shields.io/pypi/dm/failmatrix?color=8B5CF6&amp;label=PyPI%20Downloads%20(last%20month)&amp;style=flat-square" alt="PyPI download count for the last month" /></a>
  <a href="https://github.com/Mohit-25-tech/FailMatrix/graphs/contributors"><img src="https://img.shields.io/github/contributors/Mohit-25-tech/FailMatrix?color=A855F7&amp;label=Contributors&amp;style=flat-square" alt="GitHub contributors" /></a>
</p>

<p align="center">
  <strong>Deterministic, read-only CI failure intelligence toolkit for GitHub Actions.</strong><br />
  Group repeated failures, compare against exact base-branch evidence, track local history, import JUnit XML, detect flaky tests, and compare PRs — with zero LLMs, cloud backends, or GitHub writes.
</p>

<p align="center">
  <a href="#quick-start">Quick Start</a> ·
  <a href="#features">Features</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="#cli-reference">CLI Reference</a> ·
  <a href="#github-actions-integration">GitHub Action</a> ·
  <a href="#security-and-limits">Security &amp; Limits</a> ·
  <a href="#contributing">Contributing</a>
</p>

---

> **Release status:** The latest published release on PyPI is **[`v0.2.0`](https://pypi.org/project/failmatrix/0.2.0/)** (2027-01-01 UTC). See the [changelog](https://github.com/Mohit-25-tech/FailMatrix/blob/main/CHANGELOG.md#020-2027-01-01) for release details.

## Why FailMatrix?

When a pull request fails across a matrix of workflows, operating systems, and Python versions, triaging in the GitHub UI means opening logs one by one, mentally deduplicating stack traces, and guessing whether a failure already existed on `main`.

| Manual CI triage | With FailMatrix |
| --- | --- |
| Open dozens of raw Actions logs across reruns and matrix jobs | Collect bounded metadata and logs for a PR or run in one command |
| Visually scan noisy ANSI logs for the actual root error | Deterministic classification across 12 failure categories plus `unknown` |
| Spot whether six red checks are one bug or six different bugs | Exact SHA-256 fingerprinting groups supported failures with source links |
| Manually hunt down matching base-branch runs at the exact SHA | Verifies workflow trees, runner labels, steps, and timing before attributing |
| Lose context after logs expire on GitHub | Opt-in local SQLite history keeps sanitized fingerprints and outcomes |
| Copy raw logs that might leak tokens or control sequences | Redacts known secrets, signed URLs, auth headers, and escape codes first |

## Features

| Capability | Description | Availability |
| --- | --- | --- |
| **Read-only ingestion** | Collects PR or workflow run metadata, attempts, jobs, and bounded failed-job logs with failed-step fallback | `v0.2.0` |
| **Log classification** | Deterministic rules for `build`, `configuration`, `dependency`, `lint`, `network`, `performance`, `permission`, `repository_policy`, `resource`, `test`, `timeout`, `typecheck`, and `unknown` | `v0.2.0` |
| **Fingerprinting & grouping** | Normalizes paths, line offsets, addresses, and Bazel action counts; groups exact supported failures with source provenance | `v0.2.0` |
| **Base-branch attribution** | Compares PR failures against verified exact base-SHA push runs with local reusable workflow tree verification | `v0.2.0` |
| **Reports (Terminal / Markdown / JSON)** | Human triage output, escaped Markdown reports, and structured JSON with counts, coverage limits, and next steps | `v0.2.0` |
| **Security & redaction** | Strips ANSI/bidi/control chars, redacts known token prefixes, auth headers, private keys, and signed URLs | `v0.2.0` |
| **GitHub Action** | Composite action generating Markdown artifact reports without checking out PR code | `v0.2.0` |
| **Multi-failure diagnostics** | Retains `additional_diagnoses` (and `diagnoses_limited`) per job, including secondary JS/Node trailing frames | `v0.2.0` |
| **Compact JSON (`--omit-logs`)** | Drops `runs[].attempts[].jobs[].log` before redaction while retaining counts, classifications, excerpts, and links | `v0.2.0` |
| **Fast-path CPU optimization** | ASCII fast path in `clean_text()`, `_RedactedStr` skip for repeated passes, and rule-literal pre-filtering in `classify_log()` | `v0.2.0` |
| **Local failure history** | Opt-in SQLite store (`--save-history`, `failmatrix history`) with atomic replay, retention pruning, and deletion | `v0.2.0` |
| **JUnit XML import** | Imports explicit local pytest/CI test outcomes (`history import-test-results --junit`) bound to saved GitHub jobs | `v0.2.0` |
| **Flaky-test detection** | Offline `failmatrix flaky` analysis over explicit, operator-trusted test-result manifests | `v0.2.0` |
| **Cross-PR failure comparison** | `failmatrix compare` finds shared, recurring, and potentially PR-specific signatures online or offline | `v0.2.0` |

## Installation

Requires **Python 3.11+**. Use [`uv`](https://docs.astral.sh/uv/) (recommended) or `pip`:

```sh
# Published release (v0.2.0)
uv tool install failmatrix==0.2.0
failmatrix --version

# Development checkout
git clone https://github.com/Mohit-25-tech/FailMatrix.git
cd FailMatrix
uv sync --locked
uv run --locked failmatrix --version
```

### Authentication

FailMatrix reads credentials in this order:

1. `GH_TOKEN` environment variable
2. `GITHUB_TOKEN` environment variable
3. Active GitHub CLI session (`gh auth login`)

Pass `--anonymous` to ignore local credentials for public metadata requests. Fine-grained tokens need **Actions (read)** and **Pull requests (read)**, plus **Contents (read)** for revision and workflow verification.

## Quick Start

Try the [offline demo](#terminal-demonstration) after cloning and syncing,
or analyze a public PR with the installed CLI.

```sh
# Connectivity check (terminal report)
failmatrix ingest https://github.com/Mohit-25-tech/FailMatrix/pull/23

# Shareable Markdown report for a workflow run
failmatrix ingest --format markdown https://github.com/pallets/click/actions/runs/48371594464 > report.md

# Structured JSON evidence (add --omit-logs to omit job log bodies)
failmatrix ingest --format json https://github.com/pytorch/pytorch/actions/runs/50650811245 > evidence.json

# Inspect one specific attempt
failmatrix ingest https://github.com/OWNER/REPO/actions/runs/RUN_ID/attempts/1
```

> **Note:** Use a **PR URL** for the broadest base-branch attribution. When inspecting an earlier attempt directly, the failed-run count still reflects the latest run outcome, and missing-check warnings apply only when the latest attempt was collected.

## Terminal Demonstration

From a synced checkout, run the [sample-log demo](https://github.com/Mohit-25-tech/FailMatrix/blob/main/benchmarks/demo_report.py).
It invokes the same CLI report pipeline with mocked GitHub responses and
synthetic CI logs. No API keys required.

```sh
uv run --locked --offline python benchmarks/demo_report.py
```

```text
FailMatrix CI report

PR #42  head 1111111111111111111111111111111111111111  base 2222222222222222222222222222222222222222
Collected 2 runs, 2 attempts, 4 jobs.
Failed checks observed: 4 job attempts.
Failed workflow attempts: 2 of 2 collected.
Runs whose latest attempt failed: 2 of 2.
Logs downloaded: 4

Failure grouping: 4 occurrences, 2 unique supported failures, 0 ungrouped.

failure-61af5ae43767733ee8b781b025a143b642763c7187bba61b64ddd4a4eaae3a9d  test  2 occurrences

Attribution: observed pre-existing failure

- A comparable base job reproduced the exact failure before the PR job.
- Job 10001: test (downloaded) · source https://github.com/example/project/actions/runs/10/job/10001 · Workflow 1 / tests (case 1, Python 3.11) · attempt 1 https://github.com/example/project/actions/runs/10/attempts/1 · test tests/test_cart.py::test_export · AssertionError: expected value
- Job 11001: test (downloaded) · source https://github.com/example/project/actions/runs/11/job/11001 · Workflow 2 / tests (case 1, Python 3.11) · attempt 1 https://github.com/example/project/actions/runs/11/attempts/1 · test tests/test_cart.py::test_export · AssertionError: expected value
- Baseline https://github.com/example/project/actions/runs/20/job/20001 · matching baseline failure · AssertionError: expected value
- Baseline https://github.com/example/project/actions/runs/21/job/21001 · matching baseline failure · AssertionError: expected value

Next step: Review the linked base failure for context.

failure-c6bac05c0dde124a3d55a5770a19866a8e83c9ff225ab8ea55682e27f36c79a1  test  2 occurrences

Attribution: suspected PR regression

- Every affected execution had a comparable pass at the exact base SHA.
- Job 10000: test (downloaded) · source https://github.com/example/project/actions/runs/10/job/10000 · Workflow 1 / tests (case 0, Python 3.11) · attempt 1 https://github.com/example/project/actions/runs/10/attempts/1 · test tests/test_cart.py::test_checkout · AssertionError: expected value
- Job 11000: test (downloaded) · source https://github.com/example/project/actions/runs/11/job/11000 · Workflow 2 / tests (case 0, Python 3.11) · attempt 1 https://github.com/example/project/actions/runs/11/attempts/1 · test tests/test_cart.py::test_checkout · AssertionError: expected value
- Baseline https://github.com/example/project/actions/runs/20/job/20000 · passing baseline
- Baseline https://github.com/example/project/actions/runs/21/job/21000 · passing baseline

Next step: Reproduce the job and inspect related PR changes. Open the failed test and source frame to reproduce the assertion locally.
```

JSON mode emits the matching structured `summary` object alongside `runs`, `grouping`, `attribution`, and `notes`:

```json
{
  "summary": {
    "run_count": 2,
    "attempt_count": 2,
    "job_count": 4,
    "failed_check_count": 4,
    "failed_attempt_count": 2,
    "failed_run_count": 2,
    "failed_runs_without_checks": 0,
    "workflow_failures_without_jobs": [],
    "unique_failure_count": 2,
    "ungrouped_occurrence_count": 0,
    "log_status_counts": {
      "downloaded": 4
    },
    "analysis_status": "complete_for_collected_runs",
    "recommended_next_steps": []
  }
}
```

> Pass `--omit-logs` with `--json` or `--format json` to exclude raw `runs[].attempts[].jobs[].log` bodies while keeping all counts, `log_status`, `log_scope`, classifications, excerpts, links, and attribution.

## How It Works

### Classification, Fingerprinting, Grouping & Attribution

1. **Classification** (`classification.py`) parses ANSI-cleaned log lines into one of 12 categories (`build`, `configuration`, `dependency`, `lint`, `network`, `performance`, `permission`, `repository_policy`, `resource`, `test`, `timeout`, `typecheck`) or `unknown`, respecting runner step boundaries and keeping generic wrapper messages out of the way of real failures. Secondary distinct failures are preserved in `additional_diagnoses` (bounded by `diagnoses_limited`).
2. **Fingerprinting** produces a deterministic SHA-256 hash over normalized `[category, primary_test_id, exception_type, message, site]` — stripping runner workspace prefixes, memory addresses, line/column offsets, and volatile Bazel action counts.
3. **Grouping** (`grouping.py`) merges exact supported fingerprints within one PR revision (or standalone run). Partial logs, `unknown` failures, redacted evidence, summary-only lines without explicit Bazel `FAIL:` target+outcome evidence, and unverified revisions remain ungrouped.
4. **Baseline comparison** (`attribution.py`) compares each supported group against push runs at the exact PR base SHA after checking workflow content parity (caller + local reusable workflows), runner labels, runner group, step identity, and completion timing:
   - **Suspected PR regression:** every affected execution has a comparable passing baseline and no conflicting candidate.
   - **Observed pre-existing failure:** a comparable baseline reproduced the same normalized failure before the PR job started.
   - **Possible flaky behavior:** a comparable later attempt passed after a test failure in the same PR run, or after a matching test failure in the same baseline run.
   - **Inconclusive:** collected evidence does not support a stronger verdict.

### Local History, Flaky Detection & Cross-PR Comparison

All three capabilities are **opt-in**, local-first, and omit raw logs, failure messages, and credentials from SQLite:

- **Historical failure tracking** ([`docs/HISTORY_STORAGE.md`](https://github.com/Mohit-25-tech/FailMatrix/blob/main/docs/HISTORY_STORAGE.md)) — save sanitized fingerprints and execution metadata with `ingest --save-history`, query by repository/category/UTC date with `failmatrix history`, preview or apply retention with `history prune`, and remove a repository completely with `history forget`. Private/internal repos require `--allow-private-history`.
- **Flaky-test detection** ([`docs/FLAKY.md`](https://github.com/Mohit-25-tech/FailMatrix/blob/main/docs/FLAKY.md)) — import explicit, operator-trusted test-result manifests (`schema_version: 1`, see [`examples/flaky/test-results.json`](https://github.com/Mohit-25-tech/FailMatrix/blob/main/examples/flaky/test-results.json)) with `history import-test-results --trust-source`, then run `failmatrix flaky` offline to classify **suspected flaky** (moderate/high confidence based on transition count), **recurring failure**, or **insufficient evidence**.
- **Cross-PR failure comparison** ([`docs/COMPARISON.md`](https://github.com/Mohit-25-tech/FailMatrix/blob/main/docs/COMPARISON.md)) — run `failmatrix compare` online (explicit PRs or `--discover`) or `--offline` against saved history to classify signatures as **shared**, **recurring**, **potentially PR specific**, or **observed in one PR** within matching verified workflow and runner contexts.

```sh
# History
failmatrix history init
failmatrix ingest https://github.com/OWNER/REPO/pull/123 --save-history
failmatrix history --repo OWNER/REPO --category test --since 2026-12-01 --limit 20 --format json

# Flaky-test detection (offline over trusted manifests)
failmatrix history import-test-results attempt-1.json --trust-source
failmatrix flaky --repo OWNER/REPO --workflow .github/workflows/tests.yml --test 'tests/test_cart.py::test_add'

# Cross-PR comparison (online or offline)
failmatrix compare --repo OWNER/REPO --pr 123 --pr 456 --format markdown
failmatrix compare --repo OWNER/REPO --pr 123 --pr 456 --save-history
failmatrix compare --repo OWNER/REPO --pr 123 --pr 456 --offline
```

See the [local JUnit import guide](https://github.com/Mohit-25-tech/FailMatrix/blob/main/docs/JUNIT.md) for a pytest example.

Sample synthetic terminal outputs:

```text
# failmatrix history --repo example/project
example/project [v1] test aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa: 2 occurrence(s), 2 run(s) (2026-12-01T00:00:00Z to 2026-12-01T00:02:00Z)

# failmatrix flaky --repo example/project
Test outcomes are trusted-source assertions bound to saved GitHub jobs.
example/project / tests/test_cart.py::test_export: suspected flaky (moderate)
  1 failed / 2 explicit outcomes
  1 comparable failure-to-pass transition(s) in the same run.
  failed: https://github.com/example/project/actions/runs/10/job/1001 (attempt 1)
  passed: https://github.com/example/project/actions/runs/10/job/1002 (attempt 2)

# failmatrix compare --repo example/project --pr 101 --pr 102 --offline
Cross-PR comparison for example/project

Signature matches and diagnostic categories do not establish cause.

- PR #101 https://github.com/example/project/pull/101 · complete inventory · 2 jobs · 0 failed jobs without a supported signature · 0 jobs with unverified workflow context
  Log evidence: downloaded:job (1)
- PR #102 https://github.com/example/project/pull/102 · complete inventory · 1 jobs · 0 failed jobs without a supported signature · 0 jobs with unverified workflow context
  Log evidence: downloaded:job (1)

shared · 2 occurrence(s) · PRs #101, #102

Signature v1 aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa · test or source diagnostic
Context: matching observed configuration · recurring
First seen 2026-12-01T00:00:00Z · last seen 2026-12-01T00:02:00Z
- Job 1001 https://github.com/example/project/actions/runs/10/job/1001 · attempt 1 https://github.com/example/project/actions/runs/10/attempts/1 · tests (3.11)
- Job 2001 https://github.com/example/project/actions/runs/20/job/2001 · attempt 1 https://github.com/example/project/actions/runs/20/attempts/1 · tests (3.11)
```

## Architecture

### System Architecture

```mermaid
flowchart LR
    Target["PR or Run URL"] --> CLI["Typer CLI (cli.py)"]
    CLI --> GH["Read-only GitHub Adapter (github.py)"]
    GH --> API["GitHub REST API & Log Storage"]
    GH --> Sec["Redaction & Sanitization (security.py)"]
    Sec --> Cls["Classification & Fingerprinting (classification.py)"]
    Cls --> Grp["Revision Grouping (grouping.py)"]
    Grp --> Attr["Baseline Attribution (attribution.py)"]
    Attr --> Rep["Report Builder & Renderer (reporting.py)"]
    Rep --> Out["Terminal / Markdown / JSON"]
    Cls -. "opt-in (--save-history)" .-> Hist["SQLite History (history/)"]
    JUnit["Trusted JUnit / JSON Manifests"] -. "opt-in (import-test-results)" .-> Hist
    Hist -. "offline" .-> Flaky["Flaky Detector (flaky.py)"]
    Hist -. "online / offline" .-> Cmp["Cross-PR Comparison (comparison.py)"]
```

### CI Analysis Workflow

```mermaid
flowchart TD
    A["Parse & validate GitHub.com URL"] --> B["Fetch PR / run / attempt / job metadata"]
    B --> C["Download bounded failed logs (step fallback if oversized)"]
    C --> D["Clean control chars & redact secrets"]
    D --> E["Classify failures & compute SHA-256 fingerprints"]
    E --> F{"Supported complete evidence?"}
    F -- "No" --> U["Mark ungrouped with explicit reason"]
    F -- "Yes" --> G["Group exact fingerprints within revision"]
    G --> H{"Comparable base SHA run verified?"}
    H -- "Passing baseline" --> V1["Suspected PR regression"]
    H -- "Matching failure" --> V2["Observed pre-existing failure"]
    H -- "Pass after test failure" --> V3["Possible flaky behavior"]
    H -- "Missing / incompatible" --> V4["Inconclusive"]
    U --> R["Render report with source links & next steps"]
    V1 --> R
    V2 --> R
    V3 --> R
    V4 --> R
```

## GitHub Actions Integration

Use the composite action in [`action.yml`](https://github.com/Mohit-25-tech/FailMatrix/blob/main/action.yml) to generate a Markdown diagnostic artifact without checking out PR code. Copy [`examples/github-action.yml`](https://github.com/Mohit-25-tech/FailMatrix/blob/main/examples/github-action.yml) into `.github/workflows/` and replace `REPLACE_WITH_REVIEWED_COMMIT_SHA` with a reviewed commit that pins the desired PyPI version, such as the one below.

The action at `@v0.2.0` installs `failmatrix==0.1.2`. The action on `main` installs `failmatrix==0.2.0`. The example pins the reviewed commit used in the [hosted smoke test](https://github.com/Mohit-25-tech/FailMatrix/actions/runs/53107232937).

```yaml
name: Diagnose CI with FailMatrix

on:
  workflow_dispatch:
    inputs:
      target:
        description: PR or workflow run URL in this repository
        required: true
        type: string

permissions:
  actions: read
  contents: read
  pull-requests: read

jobs:
  diagnose:
    runs-on: ubuntu-latest
    timeout-minutes: 8
    steps:
      - name: Generate report
        id: failmatrix
        uses: Mohit-25-tech/FailMatrix@8a5bff6e8141d2e7407ba2826c7768d3198d03e4
        with:
          url: ${{ inputs.target }}
          token: ${{ github.token }}
      - name: Upload diagnostic report
        uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9 # v7.0.2
        with:
          name: failmatrix-report
          path: ${{ steps.failmatrix.outputs.report-path }}
          if-no-files-found: error
          retention-days: 1
```

The action runs on Ubuntu, installs its pinned PyPI version in an isolated virtual environment, and sets `report-path` and `status` (`complete_for_collected_runs`, `incomplete`, or `error`). Supply a token with read access to the target repository. `github.token` is scoped to the repository running the workflow.

## CLI Reference

| Command | Purpose | Key Options | Availability & Docs |
| --- | --- | --- | --- |
| `failmatrix --version` / `version` | Show installed version | — | `v0.2.0` |
| `failmatrix ingest <url>` | Collect evidence, group, attribute, and render a report | `--format {terminal,markdown,json}`, `--json`, `--anonymous`, `--omit-logs`, `--save-history`, `--allow-private-history`, `--history-db PATH` | `v0.2.0` |
| `failmatrix history` | Query saved failures offline | `--db PATH`, `--repo OWNER/REPO`, `--category CAT`, `--since YYYY-MM-DD`, `--until YYYY-MM-DD`, `--format {terminal,json}` | `v0.2.0` · [`HISTORY_STORAGE.md`](https://github.com/Mohit-25-tech/FailMatrix/blob/main/docs/HISTORY_STORAGE.md) |
| `failmatrix history init` | Create or migrate local history database | `--db PATH` (before subcommand) | `v0.2.0` · [`HISTORY_STORAGE.md`](https://github.com/Mohit-25-tech/FailMatrix/blob/main/docs/HISTORY_STORAGE.md) |
| `failmatrix history status` | Inspect schema version without creating a DB | `--db PATH` (before subcommand) | `v0.2.0` · [`HISTORY_STORAGE.md`](https://github.com/Mohit-25-tech/FailMatrix/blob/main/docs/HISTORY_STORAGE.md) |
| `failmatrix history import-test-results <manifest>` | Import trusted explicit test outcomes for a saved job | `--trust-source`, `--junit PATH`, `--allow-private-history`, `--db PATH` (before subcommand) | `v0.2.0` · [`FLAKY.md`](https://github.com/Mohit-25-tech/FailMatrix/blob/main/docs/FLAKY.md) · [`JUNIT.md`](https://github.com/Mohit-25-tech/FailMatrix/blob/main/docs/JUNIT.md) |
| `failmatrix history prune` | Preview or delete dated records before a UTC date | `--before YYYY-MM-DD`, `--dry-run`, `--confirm`, `--db PATH` (before subcommand) | `v0.2.0` · [`HISTORY_STORAGE.md`](https://github.com/Mohit-25-tech/FailMatrix/blob/main/docs/HISTORY_STORAGE.md) |
| `failmatrix history forget [repo]` | Delete all history for one repository | `--repo-id ID`, `--confirm`, `--db PATH` (before subcommand) | `v0.2.0` · [`HISTORY_STORAGE.md`](https://github.com/Mohit-25-tech/FailMatrix/blob/main/docs/HISTORY_STORAGE.md) |
| `failmatrix flaky` | Detect flaky/recurring tests from trusted manifests offline | `--db PATH`, `--repo OWNER/REPO`, `--workflow PATH`, `--test ID`, `--since YYYY-MM-DD`, `--until YYYY-MM-DD`, `--format {terminal,markdown,json}` | `v0.2.0` · [`FLAKY.md`](https://github.com/Mohit-25-tech/FailMatrix/blob/main/docs/FLAKY.md) |
| `failmatrix compare` | Compare failure signatures across PRs online or offline | `--repo OWNER/REPO`, `--pr N` (repeatable), `--discover`, `--limit 2..10`, `--offline`, `--db PATH`, `--save-history`, `--allow-private-history`, `--anonymous`, `--since`, `--until`, `--format {terminal,markdown,json}` | `v0.2.0` · [`COMPARISON.md`](https://github.com/Mohit-25-tech/FailMatrix/blob/main/docs/COMPARISON.md) |

Run `failmatrix <command> --help` for full option descriptions.

## Security and Limits

### Privacy & Redaction
- **Read-only GitHub access:** FailMatrix never posts comments, mutates checks, or writes to GitHub.
- **Redirect isolation:** API credentials are stripped on redirects away from `api.github.com` and only trusted GitHub/Azure log storage hosts are followed for logs.
- **Supported platforms:** `github.com` GitHub Actions only (no GitHub Enterprise Server, GitLab CI, Buildkite, or Jenkins yet). Requires Python 3.11+; local history uses standard-library SQLite.
- **Sanitization:** Strips ANSI/CSI/OSC escape sequences, bidi/format controls, and NUL bytes; redacts known token prefixes (`gh*_`, `github_pat_`, `xox*`, `AKIA`/`ASIA`, `sk_live_`/`sk_test_`, `sk-proj-`, `sk-ant-`, `AIza`, `npm_`, `hf_`, `eyJ` JWTs, `pypi-AgE*`, `glpat-*`), private keys, `Bearer`/`Basic` auth headers, cookies, URL userinfo, signed query parameters, and dirty secret dictionary keys.
- **Safe local storage:** History omits raw logs, failure messages, traces, signed URLs, and credentials. Always review generated reports before sharing publicly — see [`SECURITY.md`](https://github.com/Mohit-25-tech/FailMatrix/blob/main/SECURITY.md) for responsible disclosure.

### Resource Budgets & Evidence Limits

| Budget / Limit | Value |
| --- | --- |
| Shared network deadline (PR + baseline / compare) | `180 s` |
| HTTP request budget (PR / compare collection) | `300` requests (incl. retries) |
| HTTP request budget (baseline reader) | `80` requests |
| Single job / step log cap | `1 MiB` |
| Combined PR / compare log budget | `10 MiB` |
| Separate baseline log budget | `4 MiB` |
| Reusable workflow verification chain | `10` files, `128 KiB` per file |
| Additional diagnoses per job | `16` (`diagnoses_limited` flag when capped) |
| Cross-PR comparison | `2–10` PRs, up to `10` attempts/run, `50,000` rows |
| Test-result manifest | `1 MiB`, `5,000` results per manifest |

A verdict describes only collected evidence and cannot prove root cause. Partial, expired, missing, or unverifiable logs stay explicitly labeled `incomplete` or `inconclusive`.

## Real-World Validation

Observed on public GitHub Actions runs during release audits (live availability may change due to retention, permissions, or reruns). See [`docs/POST_RELEASE_AUDIT.md`](https://github.com/Mohit-25-tech/FailMatrix/blob/main/docs/POST_RELEASE_AUDIT.md) and [`docs/CASE_STUDIES.md`](https://github.com/Mohit-25-tech/FailMatrix/blob/main/docs/CASE_STUDIES.md) for details:

| Public source | Observed result |
| --- | --- |
| [PyTorch workflow](https://github.com/pytorch/pytorch/actions/runs/50650811245) | 7 failed jobs grouped into 1 supported test failure; attribution inconclusive |
| [JAX PR #43797](https://github.com/jax-ml/jax/pull/43797) | Surfaced volatile Bazel action counts splitting identical TPU failures (fixed in [#37](https://github.com/Mohit-25-tech/FailMatrix/issues/37) / #46) |
| [XGBoost pre-commit](https://github.com/dmlc/xgboost/actions/runs/52066758910) | 1 failed job log downloaded with insufficient evidence for classification or grouping |
| [Apache Arrow Python](https://github.com/apache/arrow/actions/runs/52344053763) | 1 failed job log classified as a test failure; remained ungrouped |
| [Click workflow](https://github.com/pallets/click/actions/runs/48371594464) | 2 failed jobs formed 1 supported group in Markdown report, flagged incomplete |

In a December 31, 2026 replay of captured public logs, FailMatrix selected
the undefined-name lint annotation in [PyTorch](https://github.com/pytorch/pytorch/actions/runs/52919587785),
classified the mypy overload error in [pandas](https://github.com/pandas-dev/pandas/actions/runs/52925455520),
and recognized the squash requirement in [JAX](https://github.com/jax-ml/jax/actions/runs/52869190529).
The workflow reports remained incomplete.

## Roadmap

| Status | Highlights |
| --- | --- |
| **Baseline (`v0.1.2`)** | Foundation, read-only ingestion, classification, fingerprinting, grouping, base-branch attribution with local reusable workflow verification, Terminal/Markdown/JSON reports, redaction, GitHub Action, chunked-log EOF & step fallback, memory reductions |
| **Added in `v0.2.0`** | Local SQLite failure history (#102, #115, #116, #118, #139), JUnit XML import (#146), flaky-test detection (#123, #144), cross-PR failure comparison (#124, #143), multi-failure `additional_diagnoses` (#98, #117), `--omit-logs` compact JSON (#103), fast-path CPU optimizations (#69), expanded token redaction (#94, #96, #142), runner/Sphinx/HTTP/runtime classification (#97, #152), Bazel validation (#46, #122), baseline step-log parity & reasons (#95, #119), preflight step fallback (#121), budget early-stop (#147), boolean metadata validation (#84) |
| **Planned / Open** | [`pytest --tb=line` support (#104)](https://github.com/Mohit-25-tech/FailMatrix/issues/104), [Rust & ESLint classification (#109)](https://github.com/Mohit-25-tech/FailMatrix/issues/109), [`compare --state` option (#136)](https://github.com/Mohit-25-tech/FailMatrix/issues/136), [`history/cli.py` test coverage (#111)](https://github.com/Mohit-25-tech/FailMatrix/issues/111) |

See [`docs/ROADMAP.md`](https://github.com/Mohit-25-tech/FailMatrix/blob/main/docs/ROADMAP.md) for MVP scope and phase boundaries.

## Contributing

Contributions of all sizes are welcome! Start from [`CONTRIBUTING.md`](https://github.com/Mohit-25-tech/FailMatrix/blob/main/CONTRIBUTING.md) and review [`docs/CI_APPROVAL.md`](https://github.com/Mohit-25-tech/FailMatrix/blob/main/docs/CI_APPROVAL.md) for fork PR workflow approval:

```sh
uv sync --locked
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy
uv run --locked coverage run -m pytest
uv run --locked coverage report
```

- **Good first issues:** [Browse `good first issue`](https://github.com/Mohit-25-tech/FailMatrix/issues?q=is%3Aopen+is%3Aissue+label%3A%22good+first+issue%22).
- **WOCS:** See the [assignment and PR guidelines](https://github.com/Mohit-25-tech/FailMatrix/blob/main/CONTRIBUTING.md#claim-an-issue-and-open-a-pr) for contributor interest, deadlines, and difficulty labels.
- **Help wanted:** [Browse `help wanted`](https://github.com/Mohit-25-tech/FailMatrix/issues?q=is%3Aopen+is%3Aissue+label%3A%22help+wanted%22).
- **Feedback & discussion:** [Early user discussion (#24)](https://github.com/Mohit-25-tech/FailMatrix/discussions/24).
- **Guides & governance:** [`HISTORY_STORAGE.md`](https://github.com/Mohit-25-tech/FailMatrix/blob/main/docs/HISTORY_STORAGE.md) · [`JUNIT.md`](https://github.com/Mohit-25-tech/FailMatrix/blob/main/docs/JUNIT.md) · [`FLAKY.md`](https://github.com/Mohit-25-tech/FailMatrix/blob/main/docs/FLAKY.md) · [`COMPARISON.md`](https://github.com/Mohit-25-tech/FailMatrix/blob/main/docs/COMPARISON.md) · [`CASE_STUDIES.md`](https://github.com/Mohit-25-tech/FailMatrix/blob/main/docs/CASE_STUDIES.md) · [`GOVERNANCE.md`](https://github.com/Mohit-25-tech/FailMatrix/blob/main/GOVERNANCE.md).
- **Release & audit docs:** [`CHANGELOG.md`](https://github.com/Mohit-25-tech/FailMatrix/blob/main/CHANGELOG.md) · [`docs/RELEASING.md`](https://github.com/Mohit-25-tech/FailMatrix/blob/main/docs/RELEASING.md) · [`docs/RELEASE_VALIDATION.md`](https://github.com/Mohit-25-tech/FailMatrix/blob/main/docs/RELEASE_VALIDATION.md) · [`docs/POST_RELEASE_AUDIT.md`](https://github.com/Mohit-25-tech/FailMatrix/blob/main/docs/POST_RELEASE_AUDIT.md).

## Contributors & Community

Thank you to everyone who has reported real-world CI edge cases, filed issues, reviewed PRs, and contributed code to FailMatrix.

<p align="center">
  <a href="https://github.com/Mohit-25-tech/FailMatrix/graphs/contributors">
    <img src="https://contrib.rocks/image?repo=Mohit-25-tech/FailMatrix" alt="FailMatrix contributors" />
  </a>
</p>

## License

FailMatrix is licensed under the [Apache License 2.0](https://github.com/Mohit-25-tech/FailMatrix/blob/main/LICENSE). If FailMatrix saves you time triaging CI failures, consider giving the repository a star.
