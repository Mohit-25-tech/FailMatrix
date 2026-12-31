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
