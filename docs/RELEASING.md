# FailMatrix release procedure

Version **0.1.2** was released on PyPI on 2026-12-29. Its wheel was
independently installed from PyPI with a cold cache and exercised outside the
checkout. See the
[v0.1.2 release](https://github.com/Mohit-25-tech/FailMatrix/releases/tag/v0.1.2),
[PyPI listing](https://pypi.org/project/failmatrix/0.1.2/), and the previous
[v0.1.1 post-release audit](POST_RELEASE_AUDIT.md).

The `pypi` environment currently authorizes exact tags `v0.1.0`, `v0.1.1`, and
`v0.1.2`. The **Protect Release Tags** ruleset (`30628967`) currently protects
`refs/tags/v0.1.0` and `refs/tags/v0.1.1` only (`refs/tags/v0.1.2` is not yet
included).

To protect `v0.1.2` and future releases without blocking authorized tag creation:

- Either add each newly released tag (`refs/tags/vX.Y.Z`) to ruleset `30628967`
  **after** cutting the tag, **or** keep the `creation` rule scoped only to
  already-published tags while applying `update`, `deletion`, and
  `non_fast_forward` to `refs/tags/v*` (so authorized maintainers can still
  create a new `vX.Y.Z` tag, while existing release tags remain immutable).
- Verify ruleset bypass actors before enabling a `creation` rule on `refs/tags/v*`,
  otherwise creating the next release tag will be blocked.

For a future release, update the version, lockfile, and changelog together with
`action.yml`'s pinned `failmatrix==X.Y.Z` install and the hard-coded version
references in `.github/workflows/publish-pypi.yml`: the workflow name
(`Publish vX.Y.Z to PyPI`), `concurrency.group` (`publish-pypi-vX.Y.Z`), and
the `jobs.build.if` tag guard (`refs/tags/vX.Y.Z`). The release build uses
locked `uv build` and `uv run --locked --only-group dev twine check --strict
dist/*` with no unhashed `pip install`. Preserve existing tag protections and
authorize the new tag in the `pypi` environment. Merge the reviewed commit
through the required checks and run the validations in
[CONTRIBUTING.md](../CONTRIBUTING.md). After release approval, dispatch
`publish-pypi.yml` at the matching tag. Verify the new version from PyPI in a
fresh environment.

The OpenSSF Scorecard workflow reports advisory results in its Actions job
summary on main updates, weekly, or on manual dispatch. The weekly
`dependency-audit.yml` workflow scans `uv.lock` with a checksum-verified
`osv-scanner` binary in non-blocking advisory mode. CodeRabbit and Copilot
reviews are optional. Maintainers merge through PRs after the required CI,
dependency review and CodeQL checks pass.
