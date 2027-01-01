# Changelog

## 0.2.0 (Unreleased)

### Added

- Opt-in local SQLite failure history (`--save-history`, `failmatrix history`, plus `init`, `status`, `prune`, and `forget` subcommands) with schema migrations `1 → 2 → 3`, atomic replay, retention pruning (`pr_revisions` included on schema `>= 3`), missing-database hints, pre-flight `--history-db` validation before collection, and `--allow-private-history` gating (#102, #115, #116, #118, #139).
- Local JUnit XML import for explicit pytest/CI test outcomes via `history import-test-results --junit` (#146).
- Offline flaky-test detection (`failmatrix flaky`) over operator-trusted manifests with terminal, Markdown, and JSON reports (#123, #144).
- Cross-PR failure comparison (`failmatrix compare`) supporting explicit PRs, `--discover`, and `--offline` mode with step provenance verification (#124, #143).
- Multi-failure per-job diagnostics via additive `additional_diagnoses` and `diagnoses_limited` fields, including secondary JS/Node trailing frames (#98, #117).
- Compact JSON output flag (`--omit-logs`) to drop raw job log bodies while retaining counts, classifications, excerpts, links, and attribution (#103).
- Possible flaky-behavior attribution when a comparable later attempt passes after a test failure in the same run (#100).
- Composite GitHub Action (`action.yml`) for artifact-based Markdown reports without checking out untrusted PR code (#90, #91).
- Offline keyless demo (`benchmarks/demo_report.py`) and contributor scaffolding (issue forms, `GOVERNANCE.md`, devcontainer) (#151).

### Fixed

- Pytest frame extraction, summary context filtering, and grouping accuracy (#88, #89).
- Unclosed `::group::` markers, runner/Sphinx/HTTP classification, custom container wrapper fallback, and runtime-error priority over echoed shell commands (#86, #93, #97, #152).
- Bazel summary fingerprinting and explicit target validation (#46, #122).
- `use_failed_step` fallback on unusable, `5xx`, `429`, and `422` responses (#87, #121).
- Baseline step-log parity and clearer baseline log reasons (#95, #119).
- `failed_runs_without_checks` single-attempt reporting and boolean metadata rejection in `is_int` (#84, #85).
- Early stop of attempt collection when the shared collection budget is exhausted (#147).
- Preserve incomplete test reports across reimports and reject unverifiable job steps before writing imported results (#132, original PR #145, merged in #172).
- Preserve parameterized pytest identifiers with spaces and nested brackets (#63).

### Performance

- ASCII fast path in `clean_text()`, `_RedactedStr` skip tag for repeated redaction passes, and rule-literal pre-filtering in `classify_log()` (#69).

### Security

- Expanded secret redaction for `npm_`, `hf_`, `pypi-AgE*`, `glpat-*`, `sk-proj-`, and `sk-ant-` tokens and dirty dictionary keys (#94, #96, #142).

### CI, tests, and maintenance

- Added contributor eligibility warnings, opt-in issue assignment with a three-issue cap, seven-day deadlines with a day-five reminder, and WOCS difficulty label sync. Automatic PR closure requires a maintainer-approved cutoff and grandfathers older PRs (#153, #155, #156, #173–#175).
- Prevent ambiguous PR references from reserving issues for duplicate checks and retry expiry notices without touching reassigned issues (#176).
- Document direct pytest JUnit imports and checking the local history schema before initialization. Label changes under `.github/scripts/` as CI work (#169, #170).
- Expanded test coverage for GitHub uncovered paths and flaky exclusion logic (#99, #166).
- Added advisory `dependency-audit.yml` workflow, hardened `check_docs.py`, added Apache 2.0 SPDX headers, removed the legacy Gemini review workflow, fixed PR merge thanks comments, and refreshed README documentation (#92, #101, #125, #126, #127, #138, #140).

## 0.1.2 (2026-12-29)

### Fixed

- Reject conflicting `--json` and `--format` options before credential lookup or network access (#26, #30).
- Distinguish complete exact-limit chunked logs from truncated downloads (#28, #32) and fall back to a single failed-step log on chunked overflow while enforcing the combined log byte budget and keeping the capped job log on step errors (#57, #68).
- Report failed workflow attempts independently of each run's latest conclusion with `summary.failed_attempt_count` (#29, #33), fix singular/plural count grammar (#12, #19), and distinguish `action_required` approval gates from failed checks (#70).
- Show `failed step only` log scope in terminal and Markdown reports (#25, #52), omit dangling terminal `source` labels for invalid job URLs (#42, #44), and separate bullet lists from following log counts and next steps (#39, #50).
- Avoid assertion and source-frame advice for test failures without a trace or assertion (#40, #51), prefer explicit test exceptions over displayed assertion snippets (#70), and keep classified evidence scoped to its runner step (#65).
- Normalize diagnostic paths (including Windows drive letters and `line,col` locations) without stripping numeric arguments from dotted calls (#67).
- Align matching-baseline attribution reasons with their verdict (#58, #61), require matching local reusable workflow trees (up to 10 files / 128 KiB each) during baseline comparison (#66), clarify anonymous HTTP 401 error wording (#41, #48), and reject invalid `run_attempt` metadata during collection (#38, #45).

### Performance

- Reduce peak memory during multi-job report construction by reusing private report lists and fast-pathing printable strings in `clean_text()` (#15, #35).

### Packaging and maintenance

- Add `pyyaml` runtime dependency (and `types-pyyaml` dev dependency) for bounded local reusable workflow parsing (#66).
- Automate safe `pull_request_target` Gemini advisory reviews on `main` (#34), document fork PR CI approval policy (#49), refresh README and post-release audit docs (#31, #60), and share the offline synthetic report fixture between tests and benchmarks (#16, #43).

## 0.1.1 (2026-12-28)

- Replace the checkout evidence regex with a linear parser for Git fetch options. Exact refspec and merge-parent verification are preserved.
- Clarify the next step for possible flaky failures and document collecting a single workflow attempt.
- Add cross-platform CI, CodeQL, dependency review, advisory Scorecard, and an optional maintainer-triggered Gemini review.

- Improve pytest diagnostics, same-run grouping, workflow-only outcomes, and baseline discovery.
- Retrieve oversized logs by failed step when available and retain partial evidence on transient errors.
- Add the `--version` flag alongside the existing version command.

## 0.1.0

First public beta.

- Added terminal, Markdown, and JSON diagnostic reports with coverage and next steps.
- Added centralized secret redaction, control-sequence sanitization, and stricter GitHub request and download limits.

- Attribute supported failure groups using comparable CI evidence at the exact base revision.

- Group exact, supported failure fingerprints within one PR revision and preserve job and workflow evidence for every occurrence.

- Added deterministic per-job log classification, extracted failure evidence, and normalized fingerprints to ingestion.

- Added read-only GitHub Actions ingestion from PR and workflow run URLs, including attempt and job metadata and bounded failed-job logs.
- Added installable CLI with help and version commands.
- Added local development checks, GitHub Actions CI, and project documentation.
