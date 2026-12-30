# Local failure history

History is opt-in. An ordinary ingest keeps its existing output and does
not create or read a database.

```sh
failmatrix history init
failmatrix ingest https://github.com/OWNER/REPO/pull/123 --save-history
failmatrix history --repo OWNER/REPO --category test --since 2026-12-01 --until 2027-01-01
failmatrix history --repo OWNER/REPO --format json
failmatrix history prune --before 2026-10-01 --dry-run
failmatrix history prune --before 2026-10-01 --confirm
failmatrix history forget OWNER/REPO --confirm
```

On schema 3 and later, both prune commands report a `pr_revisions` count.
It includes revisions observed before the cutoff that have no remaining
attempts, including those whose last attempt is removed by this prune.

The default database is `failmatrix/history.sqlite3` under Windows
`LOCALAPPDATA`, macOS Application Support, or Linux `XDG_DATA_HOME`
(default `~/.local/share`). Put `--db PATH` before any history subcommand
and use `--history-db PATH` with `ingest --save-history`. History filters
are options on the history query. Only `forget` takes a repository as
a positional argument. Use `forget --repo-id ID --confirm` if a repository
name has been reused. Query JSON is versioned independently of ingest JSON.

## What gets saved

History stores sanitized run, attempt, and job metadata, including successful
jobs and available execution identifiers, runner labels, step outcomes, and
workflow revisions. It stores supported primary and additional fingerprints
once per job attempt and fingerprint version. It omits raw logs, diagnostic
messages, test traces, credentials, signed URLs, and arbitrary API responses.

First and last seen use the observed job start times in UTC. Query filters
include `--since` and exclude `--until`. A missing timestamp remains unknown
and does not match a date filter. Counts describe retained evidence within the
filters. A rerun is a separate occurrence, while downloading the same attempt
again does not add one. Missing or partial logs do not replace stronger evidence
or count as verified failures. History does not establish regression, flakiness,
or the first time a failure ever occurred.

## Privacy and retention

FailMatrix checks repository identity and visibility before saving. To save
private or internal evidence, add `--allow-private-history` to that ingestion.
The database is local and unencrypted. Protect it and any backups as sensitive
metadata. Use a local filesystem and keep the database outside the checkout.

There is no automatic retention. Pruning previews by default and removes dated
records only after confirmation. Undated records remain until the repository
is forgotten. Forgetting removes the repository, including all its observations.
SQLite secure deletion does not erase previous copies or backups.

SQLite updates are transactional. A busy, foreign, corrupt, or unsupported
database produces a history error. If saving fails, ingest still emits its
normal report, writes the error to stderr, and exits with status 1. Back up
an existing database before running a schema upgrade with `history init`.
