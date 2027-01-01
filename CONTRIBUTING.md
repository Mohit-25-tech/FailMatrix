# Contributing

Use Python 3.11 or later and uv. Make changes on a feature branch. Keep pull requests focused on the current phase in the [roadmap](docs/ROADMAP.md) and include tests for changed behavior.

Clone the repository and install the locked development dependencies. In
VS Code with Dev Containers, **Reopen in Container** uses Python 3.11 and
runs `uv sync --locked --python 3.11` during setup. Local development uses
the same uv commands.

```sh
git clone https://github.com/Mohit-25-tech/FailMatrix.git
cd FailMatrix
uv sync --locked
uv run --locked failmatrix --version
uv run --locked failmatrix --help
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked pytest
uv build
```

### Offline demo and tests

After setup, use `uv run --locked --offline python benchmarks/demo_report.py`
to print a CI report using synthetic job logs. The demo and test suite run
offline with no accounts or API keys required. Use
`uv run --locked --offline pytest tests/test_end_to_end.py` to exercise
the mocked GitHub pipeline.

### Environment variables

| Variable | Use |
| --- | --- |
| `GH_TOKEN` / `GITHUB_TOKEN` | Optional live GitHub credentials, tried in that order before the GitHub CLI session. Use repository-scoped read permissions. |
| `LOCALAPPDATA` | Overrides the default history data directory root on Windows. |
| `XDG_DATA_HOME` | Overrides the default history data directory root on Linux. |

FailMatrix reads the process environment. Set credentials through your shell
or use `gh auth login`. Keep API access in the GitHub adapter, diagnostic rules
independent of rendering, and reports honest about missing evidence.

## Good first contributions

These are small areas to investigate, subject to a focused issue and tests:

- Add sanitized parser fixtures for an unsupported Python test runner, preserving an unknown result when the log lacks enough evidence.
- Add a regression case for an incomplete workflow or unavailable job log and verify the report explains the gap.
- Improve wording for one confusing diagnostic next step using an existing report fixture, without changing its verdict.
- Clarify a documentation example or command after reproducing it locally.

Check for an existing issue or PR before starting. Leave a comment describing
the part you want to take on when work might overlap. Use the [issue chooser](https://github.com/Mohit-25-tech/FailMatrix/issues/new/choose)
to report a bug, request a feature, or propose a contributor task. Read the
[code of conduct](CODE_OF_CONDUCT.md) and see [governance](GOVERNANCE.md)
for ways to take on more responsibility.

Use synthetic or sanitized fixtures. Remove credentials and private CI data from issues and pull requests. Report vulnerabilities privately as described in [SECURITY.md](SECURITY.md).

## AI contribution policy

AI tools are optional. Review and understand every submitted change, verify
claims and test results yourself, and disclose substantial generated code or
analysis in the PR. Keep secrets, private logs, and contributor data out of
external tools. Include the commands you ran and their actual results.

## Claim an issue and open a PR

- Select **Contributor interest** when filing a bug or feature request. The
  bot can assign you when the issue is open, unassigned, and labeled
  `good first issue` or `help wanted`. Automatic assignment allows one
  assignee per issue and up to three open issue assignments per contributor.
  Ask a maintainer for a manual assignment. Use `/unassign` to release your
  own assignment. Bot-managed assignments expire 168 hours after GitHub records
  the assignment. The bot sends one reminder starting on day five. Open a linked
  PR before the deadline to protect your assignment. Drafts count. The hourly
  scanner releases expired assignments without a qualifying PR and posts a
  notice. Maintainers manage manual assignments.
- Open one PR per issue. Put `Fixes #NUMBER` on its own line in the PR body and
  keep the issue open until the PR lands. The eligibility warning explains
  missing references, missing assignments, and earlier eligible PRs.
- Wait for assignment before opening a PR. For duplicates, continue in the PR
  linked by the bot. After rollout, the bot comments before closing a newly
  created external PR with a verified eligibility violation. Resolve the
  reason in the comment and reopen the PR. Ambiguous or unverifiable cases
  stay open and may receive a warning.
- To activate closure after approving deployment, a maintainer sets the
  repository Actions variable `CONTRIBUTOR_GOVERNANCE_CUTOFF` to the actual
  rollout timestamp in UTC (`YYYY-MM-DDTHH:MM:SSZ`). PRs created before
  that cutoff remain warning-only on pushes and reopenings. An unset, invalid,
  or future cutoff keeps all PRs warning-only.
- WOCS assignments count toward the same three-issue cap and follow the same
  deadline. Maintainers mark participating issues with `wocs` and one of
  `level 1`, `level 2` or `level 3`. The bot mirrors these labels to open PRs
  with one explicit same-repository issue link. It copies a difficulty only
  when the issue has exactly one level. Maintainers should update the issue
  to correct its PR labels.
- After official WOCS acceptance, a maintainer creates those four repository
  labels and sets the Actions variable `CONTRIBUTOR_WOCS_ENABLED` to `true`.
  This enables label synchronization independently of the PR closure cutoff.
- If the change needs an exception, ask the repository owner or a maintainer
  with admin or maintain access. They can comment
  `/eligibility-exception REASON` on the PR and revoke it with
  `/eligibility-normal`. Exceptions cover eligibility only.
- First-time PR authors receive a welcome. Merged PRs use the existing
  thank-you workflow. External fork CI still needs maintainer approval for
  each updated commit.

See [CI approval and eligibility setup](docs/CI_APPROVAL.md) for activation
and required checks.

## CI and required merge checks

For pull requests into `main`, configure the branch ruleset to require `quality`,
`dependency-review`, `analyze` (CodeQL), and all six `Tests (OS, Python)` checks.
The Linux jobs use `ubuntu-latest` with Python 3.11, 3.12, 3.13 and 3.14.
Windows uses `windows-latest` with 3.11 and 3.14. Select the exact check names
from GitHub after their first run. Enable the dependency graph for dependency
review and use advanced setup for CodeQL. The dependency review job checks PR
dependency changes reported by GitHub and fails on moderate or higher severity.

Linux 3.11 runs the full suite under coverage and displays missing lines. The
minimum statement coverage is 92% across the installed package. The quality
job runs Ruff, mypy across all source modules, a distribution build, strict
Twine checks, and an installation of the wheel in a fresh environment outside
the checkout. To reproduce the additional checks locally, run:

```sh
uv run --locked coverage run -m pytest
uv run --locked coverage report
uv run --locked mypy
uv build
uv run --locked twine check --strict dist/*
```

Dependabot checks uv dependencies and pinned Actions weekly. Review its PRs
through the same checks. Keep fork workflow tokens read-only and disable the repository options to send
write tokens or secrets to fork pull requests. Require approval for all
external contributors so fork PR workflows wait for maintainer approval before
executing; see the [CI approval guide](docs/CI_APPROVAL.md) for the exact
repository setting, review checklist, and preserved required checks. CI runs on
ordinary pull requests with hosted runners and disables persisted checkout
credentials. CodeQL scans Python source without a build step and requests
security event upload permission. Only the separate manual tag
publishing job uses the PyPI environment and OIDC. Configure its environment
protections as described in the [release procedure](docs/RELEASING.md).
