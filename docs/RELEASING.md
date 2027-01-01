# FailMatrix release procedure

Version **0.1.2** was released on PyPI on 2026-12-29. Its wheel was
independently installed from PyPI with a cold cache and exercised outside the
checkout. See the
[v0.1.2 release](https://github.com/Mohit-25-tech/FailMatrix/releases/tag/v0.1.2),
[PyPI listing](https://pypi.org/project/failmatrix/0.1.2/), and the previous
[v0.1.1 post-release audit](POST_RELEASE_AUDIT.md).

The `pypi` environment authorizes exact tags `v0.1.0`, `v0.1.1`, `v0.1.2`, and
`v0.2.0`. The **Protect Release Tags** ruleset (`30628967`) protects
`refs/tags/v0.1.0`, `refs/tags/v0.1.1`, and `refs/tags/v0.1.2`.

To protect future releases without blocking authorized tag creation:

- Either add each newly released tag (`refs/tags/vX.Y.Z`) to ruleset `30628967`
  **after** cutting the tag, **or** keep the `creation` rule scoped only to
  already-published tags while applying `update`, `deletion`, and
  `non_fast_forward` to `refs/tags/v*` (so authorized maintainers can still
  create a new `vX.Y.Z` tag, while existing release tags remain immutable).
- Verify ruleset bypass actors before enabling a `creation` rule on `refs/tags/v*`,
  otherwise creating the next release tag will be blocked.

For a future release, use a **two-stage process** so `action.yml` never pins an
unpublished PyPI version:

1. **Stage 1 — Pre-publish PR (against `main`):**
   - Update `pyproject.toml`, `uv.lock`, and `CHANGELOG.md` for `X.Y.Z`.
   - Update the hard-coded version references in
     `.github/workflows/publish-pypi.yml`: the workflow name
     (`Publish vX.Y.Z to PyPI`), `concurrency.group` (`publish-pypi-vX.Y.Z`),
     and the `jobs.build.if` tag guard (`refs/tags/vX.Y.Z`).
   - **Keep `action.yml` pinned to the previously published PyPI version**
     during this stage.
   - Run the validations in [CONTRIBUTING.md](../CONTRIBUTING.md), verify
     `uv.lock` with `uv lock --check`, build with `uv build`, and validate with
     `uv run --locked --only-group dev twine check --strict dist/*` (on Windows,
     pass the explicit `.whl` and `.tar.gz` paths so `dist/.gitignore` is not
     checked) with no unhashed `pip install`.
   - Merge the reviewed commit through the required checks.

2. **Authorize tag, publish, and verify on PyPI:**
   - Preserve existing tag protections and authorize exact tag `vX.Y.Z` in the
     `pypi` environment.
   - Create and push annotated tag `vX.Y.Z` on the merged Stage 1 commit on
     `main`.
   - After release approval, dispatch `publish-pypi.yml` at `refs/tags/vX.Y.Z`.
   - Verify `failmatrix==X.Y.Z` installs cleanly from PyPI in a fresh,
     cold-cache environment outside the checkout.

3. **Stage 2 — Post-publish PR (against `main`):**
   - Bump `action.yml`'s pinned `failmatrix==X.Y.Z` install now that `X.Y.Z` is
     live on PyPI.
   - Update `README.md`, `CHANGELOG.md`, and this file with the actual
     publication date, PyPI link, and released availability labels.
   - Merge through required checks, create the GitHub Release for `vX.Y.Z`, and
     add `refs/tags/vX.Y.Z` to ruleset `30628967`.

The OpenSSF Scorecard workflow reports advisory results in its Actions job
summary on main updates, weekly, or on manual dispatch. The weekly
`dependency-audit.yml` workflow scans `uv.lock` with a checksum-verified
`osv-scanner` binary in non-blocking advisory mode. CodeRabbit and Copilot
reviews are optional. Maintainers merge through PRs after the required CI,
dependency review and CodeQL checks pass.
