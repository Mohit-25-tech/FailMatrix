# Compare failures across pull requests

```sh
failmatrix compare --repo OWNER/REPO --pr 123 --pr 456 --format markdown
failmatrix compare --repo OWNER/REPO --discover --limit 5 --format json
failmatrix compare --repo OWNER/REPO --discover --state open --limit 5
failmatrix compare --repo OWNER/REPO --discover --state closed
failmatrix compare --repo OWNER/REPO --pr 123 --pr 456 --save-history
failmatrix compare --repo OWNER/REPO --pr 123 --pr 456 --offline
```

Explicit comparison uses the current head and base revisions of two to ten
PRs. Online discovery selects the most recently updated PRs (five by default,
up to ten with `--limit`). Use `--state open` for open PRs or `--state closed`
for closed PRs, including merged ones. GitHub filters by state before applying
the limit. The default, `--state all`, includes both open and closed PRs.

`--state` requires `--discover` and cannot be combined with `--pr` or `--offline`.
Offline discovery selects the latest locally observed revisions, one per PR.
The state filter changes only PR selection and leaves the JSON schema at v1.

`--since` and `--until` filter findings by UTC job start date, inclusive and
exclusive respectively. Undated observations are excluded by a date filter.
The inventory summary still describes the selected revisions.

## Interpret the results

- **Shared** means independent executions in at least two PRs produced the
  same supported fingerprint in matching observed configuration.
- **Recurring** marks a supported signature observed across distinct runs in
  a matching context. Reruns count as occurrences and retain attempt links.
- **Potentially PR specific** means the signature was observed in one PR
  and the matching job step completed successfully in every comparable
  peer execution in the selected scope. A successful step supplies no
  individual test pass or proof of uniqueness.
- **Observed in one PR** leaves comparison open when relevant peer evidence
  is missing or incompatible. A run associated with several PRs counts as
  one execution. A match relying solely on such runs is insufficient.

Matching uses the fingerprint version, base SHA, GitHub workflow identity,
verified caller and local reusable workflow contents, event, job name,
runner labels and group, step identity, and setup outcomes. Unknown or
ambiguous context stays separate. Labels and workflow files cannot attest
the runner image, resolved dependencies, or local scripts. Infrastructure
symptoms and test or source diagnostics describe the evidence, with no
conclusion about an outage, the responsible change, or regression.

Terminal and Markdown show source links and available coverage. JSON schema
version 1 includes selected PRs, revision coverage, findings, and notes.
First and last seen describe retained matching job start times. Missing,
inaccessible, or truncated logs may withhold a signature. A downloaded
failed-step log covers that step only.

## History, privacy, and limits

Online comparison can reuse matching saved full-job observations and may
retry a log when its saved fingerprint lacks step provenance. Saving a
PR revision association requires `compare --save-history`. Run
`history init` to migrate an existing database before offline comparison.
Use `--db PATH` for a custom database. Offline comparison opens the
database read-only and makes no GitHub requests. Existing history and
flaky commands keep their behavior.

If a history write fails, the report remains on stdout and the error is
also written to stderr. Add `--require-save` with `--save-history` to exit
with status 1 when any history write fails, including a partial save.

Use `--allow-private-history` to include a private or internal repository.
Offline visibility reflects the last saved metadata. Reports can contain
repository and job identifiers. Keep the local database and output secure.
History stores sanitized identifiers, fingerprints, and coverage metadata.
`history prune` and `history forget` also remove dependent observations.

Online comparison shares the 180-second collection deadline, 300 HTTP
requests, and 10 MiB log budget across the selection. The existing per-log
cap applies. Collection considers up to ten attempts per run and 50,000
observation rows. Exhausted budgets and unavailable evidence yield partial
output with available findings.
