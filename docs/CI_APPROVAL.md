# Maintainer approval for contributor PR CI

External fork pull requests use GitHub's native **fork PR workflow approval**
policy to gate CI before any contributor code or modified workflow file runs.
This avoids executing untrusted contributor code inside a privileged
`pull_request_target` context and keeps all nine required status check names
unchanged.

## Active GitHub setting

The repository enforces `all_external_contributors` (**Require approval for all
external contributors**), so every external fork pull request — including
returning contributors — requires fresh maintainer approval before any
`pull_request` workflow runs.

To verify or re-apply this setting (requires repository admin access):

1. Open **Settings → Actions → General** on `Mohit-25-tech/FailMatrix`.
2. Scroll to **Approval for running fork pull request workflows from
   contributors**.
3. Confirm **Require approval for all external contributors**
   (`all_external_contributors`) is selected.

Equivalent API command for maintainers (requires repository admin access):

```sh
gh api -X PUT repos/Mohit-25-tech/FailMatrix/actions/permissions/fork-pr-contributor-approval \
  -f approval_policy=all_external_contributors
```

Confirm the active policy with:

```sh
gh api repos/Mohit-25-tech/FailMatrix/actions/permissions/fork-pr-contributor-approval
```

## What runs automatically vs. what waits for approval

| Workflow / Review | Trigger | External fork PR | `main` push |
| --- | --- | --- | --- |
| **CI** (`Tests` × 6, `quality`, `dependency-review`) | `pull_request`, `push` | Waits for maintainer approval (`action_required`) | Automatic |
| **CodeQL** (`analyze`) | `pull_request`, `push` | Waits for maintainer approval (`action_required`) | Automatic |
| **Copilot** and **CodeRabbit** | GitHub App integrations | Automatic | N/A |
| **OpenSSF Scorecard** | `push` to `main`, schedule, manual | N/A | Automatic |
| **Dependency audit** (`osv-scanner`, advisory) | schedule, manual | N/A | N/A |

The [PR welcome](../.github/workflows/pr-welcome.yml) and
[path labeler](../.github/workflows/pr-labels.yml) use only GitHub metadata.
Each needs a maintainer-approved Actions event policy explicitly allowing
`pull_request_target` for its workflow path on the default branch. Follow
[GitHub's guidance](https://docs.github.com/en/actions/reference/security/securely-using-pull_request_target)
and scope the exception to the workflow files that need it. The labeler applies existing
labels only. `documentation` is available, and `area: tests`, `area: ci`, and
`area: history` are optional labels.

## Activate contributor eligibility

1. Approve an Actions event policy for `.github/workflows/contributor-management.yml`
   scoped to `pull_request_target`. The jobs check out only trusted `main`
   with credential persistence disabled.
2. Keep `CONTRIBUTOR_GOVERNANCE_CUTOFF` unset when verifying warnings. Use a
   disposable PR in a test repository to verify the rollout before enabling
   closure on this repository.
3. Keep `contributor-eligibility` out of the `Protect main` required status
   checks during warning-only enforcement. Retain all nine required checks,
   CodeQL rules, and the fork approval policy.

The workflow does not publish a `contributor-eligibility` status or provide a
required merge check. With the cutoff unset, eligibility is warning-only.
After maintainer approval, setting the cutoff to the rollout time in UTC
allows closure of verified ineligible external PRs created at or after that
time. Earlier PRs stay warning-only on pushes and reopenings. WOCS label sync
uses its own `CONTRIBUTOR_WOCS_ENABLED` variable. Previously published
`contributor-eligibility` commit statuses may remain visible on older commit
SHAs until a new commit is pushed. Check issue assignment before approving
external fork CI or merging. The bot requests neither approval nor merge. PR
changes, assignment changes, and maintainer commands re-evaluate open PRs; the
scheduled run and workflow dispatch reconcile missed events. The automation
serializes its own changes, while concurrent manual edits remain possible.

## Maintainer approval checklist

When an external fork PR opens or receives a new commit (`synchronize`):

1. Inspect the PR diff — especially `.github/workflows/`, `pyproject.toml`,
   `uv.lock`, and any build/test scripts — under **Files changed**.
2. On the **Conversation** tab, click **Approve and run** to authorize that
   specific commit's workflow runs.
3. Subsequent commits from the external contributor trigger fresh
   `action_required` runs, so an earlier approval does not automatically run
   newer commits.
4. `concurrency` with `cancel-in-progress: true` in `ci.yml` and `codeql.yml`
   cancels outdated in-progress runs for the same PR ref. Unapproved runs expire
   after 30 days.

## Preserved protections & platform limitations

- **All nine required checks remain unchanged** in the `Protect main` ruleset
  (`quality`, `analyze`, `dependency-review`, and all six `Tests (OS, Python)`
  matrix jobs), along with `strict_required_status_checks_policy: true` and
  CodeQL scanning.
- **Merge comments**: `pr-merged.yml` uses `pull_request_target` only for
  closed PRs and posts only after a merge. It reads event metadata without
  checking out or executing contributor code.
- **Why not a workflow-YAML or `environment` gate?** On `pull_request`, a fork
  PR can edit `.github/workflows/*.yml` and remove any YAML-level job gate or
  `environment:` requirement. GitHub's repository-level
  `all_external_contributors` setting is enforced *before* the PR's workflow
  files are parsed or executed.
- **Limitation**: `all_external_contributors` applies to external fork
  contributors (not repository owners or collaborators with write access
  pushing directly to branches in this repository).
