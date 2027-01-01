# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Mohit Nirmal and FailMatrix contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Local SQLite history, migrations, and queries."""

import json
import os
import sqlite3
import sys
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from importlib.resources import files
from pathlib import Path
from typing import Any

from failmatrix.comparison import MAX_OBSERVATIONS, LinkedAttempt, Observation, Revision
from failmatrix.history.models import (
    FINGERPRINT_VERSION,
    AttemptRecord,
    HistoryError,
    Repository,
)
from failmatrix.history.test_results import TestManifest

_APPLICATION_ID = 0x464D4853
_MIGRATIONS = ("001_initial.sql", "002_test_outcomes.sql", "003_pr_comparison.sql")
_HISTORY_TABLES = (
    {"repositories", "runs", "attempts", "jobs", "occurrences"},
    {"test_reports", "test_outcomes"},
    {"pr_revisions", "pr_attempts", "comparison_job_contexts"},
)


def default_db() -> Path:
    if os.name == "nt":
        root = Path(os.getenv("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        root = Path.home() / "Library" / "Application Support"
    else:
        root = Path(os.getenv("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return root / "failmatrix" / "history.sqlite3"


class SQLiteStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path if path is not None else default_db()

    @contextmanager
    def _connection(
        self,
        *,
        write: bool = False,
        initialize: bool = False,
        minimum_version: int = 1,
        allow_empty: bool = False,
    ) -> Iterator[sqlite3.Connection]:
        db = None
        try:
            if initialize:
                self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                try:
                    fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                except FileExistsError:
                    pass
                else:
                    os.close(fd)
            uri = self.path.absolute().as_uri()
            db = sqlite3.connect(
                f"{uri}?mode={'rw' if write else 'ro'}",
                uri=True,
                timeout=5,
                isolation_level=None,
            )
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            if write:
                db.execute("PRAGMA secure_delete = ON")
                db.execute("BEGIN IMMEDIATE")
            else:
                db.execute("BEGIN")
            self._schema(db, initialize, minimum_version, allow_empty=allow_empty)
            yield db
            db.commit()
        except sqlite3.Error as error:
            if getattr(error, "sqlite_errorcode", 0) & 255 in {
                sqlite3.SQLITE_BUSY,
                sqlite3.SQLITE_LOCKED,
            }:
                raise HistoryError("History database is busy. Retry shortly.") from None
            raise HistoryError("History database is unavailable or invalid.") from None
        except OSError:
            raise HistoryError(
                "History database or migration could not be opened."
            ) from None
        finally:
            if db is not None:
                db.close()

    @staticmethod
    def _schema(
        db: sqlite3.Connection,
        initialize: bool,
        minimum_version: int,
        *,
        allow_empty: bool = False,
    ) -> None:
        app_id = db.execute("PRAGMA application_id").fetchone()[0]
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if app_id != _APPLICATION_ID:
            empty = (
                app_id == version == 0
                and db.execute("SELECT name FROM sqlite_master LIMIT 1").fetchone()
                is None
            )
            if empty and allow_empty and not initialize:
                return
            if not (initialize and empty):
                raise HistoryError("File is not a FailMatrix history database.")
            db.execute(f"PRAGMA application_id = {_APPLICATION_ID}")
        if version > len(_MIGRATIONS):
            raise HistoryError("History schema is newer than this FailMatrix version.")
        if not initialize:
            if version < minimum_version:
                raise HistoryError("Run history init to migrate the database.")
            return
        for index in range(version, len(_MIGRATIONS)):
            sql = (
                files("failmatrix.history")
                .joinpath(_MIGRATIONS[index])
                .read_text(encoding="utf-8")
            )
            statement = ""
            for line in sql.splitlines(keepends=True):
                statement += line
                if sqlite3.complete_statement(statement):
                    db.execute(statement)
                    statement = ""
            if statement.strip():
                raise HistoryError(
                    "History migration contains an incomplete statement."
                )
            db.execute(f"PRAGMA user_version = {index + 1}")

    def initialize(self) -> None:
        with self._connection(write=True, initialize=True):
            pass

    def status(self, *, verify_tables: bool = False) -> int | None:
        if not self.path.exists():
            return None
        with self._connection() as db:
            version = int(db.execute("PRAGMA user_version").fetchone()[0])
            if verify_tables:
                self._verify_tables(db, version)
            return version

    @staticmethod
    def _verify_tables(db: sqlite3.Connection, version: int) -> None:
        tables = {
            row[0]
            for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        required = set().union(*_HISTORY_TABLES[:version])
        if not required.issubset(tables):
            raise HistoryError(
                "History database is missing required tables. Restore a backup "
                "or choose a different database."
            )

    def preflight(self) -> None:
        """Validate history for a later save without creating or migrating it."""
        # A dangling link occupies the path even though its target is missing.
        try:
            self.path.lstat()
        except FileNotFoundError:
            return
        except OSError:
            raise HistoryError("History database is unavailable or invalid.") from None
        with self._connection(allow_empty=True) as db:
            version = int(db.execute("PRAGMA user_version").fetchone()[0])
            if version == 0:
                return
            self._verify_tables(db, version)

    def save(
        self,
        repository: Repository,
        records: Iterable[AttemptRecord],
        *,
        comparison: tuple[Revision, list[LinkedAttempt]] | None = None,
    ) -> None:
        with self._connection(write=True, initialize=True) as db:
            db.execute(
                """INSERT INTO repositories(github_id, slug, visibility)
                VALUES (?, ?, ?)
                ON CONFLICT(github_id) DO UPDATE SET
                slug=excluded.slug, visibility=excluded.visibility""",
                (repository.github_id, repository.slug, repository.visibility),
            )
            repo_id = db.execute(
                "SELECT id FROM repositories WHERE github_id=?", (repository.github_id,)
            ).fetchone()[0]
            for attempt in records:
                self._save_attempt(db, repo_id, attempt)
            if comparison is not None:
                self._save_comparison(db, repo_id, *comparison)

    @staticmethod
    def _save_comparison(
        db: sqlite3.Connection,
        repo_id: int,
        revision: Revision,
        links: list[LinkedAttempt],
    ) -> None:
        revision_id = db.execute(
            """INSERT INTO pr_revisions(repository_id, number, head_sha, base_sha,
                                        observed_at, complete)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(repository_id, number, head_sha, base_sha) DO UPDATE SET
                observed_at=excluded.observed_at, complete=excluded.complete
            RETURNING id""",
            (
                repo_id,
                revision.number,
                revision.head,
                revision.base,
                revision.observed_at,
                revision.complete,
            ),
        ).fetchone()[0]
        for link in links:
            record = link.record
            attempt_id = db.execute(
                """SELECT a.id FROM attempts a JOIN runs r ON r.id=a.run_id
                WHERE r.repository_id=? AND r.github_id=? AND a.number=?
                    AND a.head_sha=?""",
                (repo_id, record.run_id, record.number, record.head_sha),
            ).fetchone()
            if attempt_id is None:
                raise HistoryError(
                    "PR association requires a matching workflow attempt."
                )
            db.execute(
                """INSERT INTO pr_attempts(revision_id, attempt_id, workflow_digest,
                                          provenance, complete) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(revision_id, attempt_id) DO UPDATE SET
                    context_conflict=pr_attempts.context_conflict OR coalesce(
                        pr_attempts.workflow_digest<>excluded.workflow_digest, 0),
                    workflow_digest=CASE
                        WHEN pr_attempts.context_conflict THEN NULL
                        WHEN pr_attempts.workflow_digest IS NULL
                            THEN excluded.workflow_digest
                        WHEN excluded.workflow_digest IS NULL
                            THEN pr_attempts.workflow_digest
                        WHEN pr_attempts.workflow_digest=excluded.workflow_digest
                            THEN pr_attempts.workflow_digest ELSE NULL END,
                    complete=excluded.complete""",
                (
                    revision_id,
                    attempt_id[0],
                    link.workflow_digest,
                    link.provenance,
                    link.complete,
                ),
            )
            for (job_id, fingerprint), step in link.steps.items():
                db.execute(
                    """INSERT INTO comparison_job_contexts
                    SELECT j.id, o.fingerprint_version, o.fingerprint, ?
                    FROM jobs j JOIN occurrences o ON o.job_id=j.id
                    WHERE j.attempt_id=? AND j.github_id=? AND o.fingerprint_version=?
                        AND o.fingerprint=?
                    ON CONFLICT DO UPDATE SET step_number=CASE
                        WHEN comparison_job_contexts.step_number=excluded.step_number
                            THEN excluded.step_number ELSE NULL END""",
                    (step, attempt_id[0], job_id, FINGERPRINT_VERSION, fingerprint),
                )

    def comparison_repository(
        self, slug: str, allow_private: bool
    ) -> Repository | None:
        if self.status() is None:
            return None
        with self._connection() as db:
            rows = db.execute(
                """SELECT github_id, slug, visibility FROM repositories
                WHERE slug=? LIMIT 2""",
                (slug,),
            ).fetchall()
        if len(rows) > 1:
            raise HistoryError("Repository name is ambiguous in history.")
        if not rows:
            return None
        repo = Repository(*rows[0])
        if repo.visibility != "public" and not allow_private:
            raise HistoryError(
                "Use --allow-private-history to compare non-public history."
            )
        return repo

    def comparison_rows(
        self, repo: Repository, selected: list[int], limit: int
    ) -> tuple[list[Revision], list[Observation], bool]:
        if self.status() != 3:
            return [], [], False
        selection = ",".join("?" for _ in selected)
        predicate = f" AND p.number IN ({selection})" if selected else ""
        with self._connection() as db:
            revisions = db.execute(
                f"""SELECT p.* FROM pr_revisions p
                JOIN repositories r ON r.id=p.repository_id
                WHERE r.github_id=? AND r.visibility=? {predicate}
                    AND p.id=(SELECT q.id FROM pr_revisions q
                        WHERE q.repository_id=p.repository_id AND q.number=p.number
                        ORDER BY q.observed_at DESC, q.id DESC LIMIT 1)
                ORDER BY p.observed_at DESC, p.number LIMIT ?""",
                (repo.github_id, repo.visibility, *selected, limit),
            ).fetchall()
            if not revisions:
                return [], [], False
            placeholders = ",".join("?" for _ in revisions)
            rows = db.execute(
                f"""SELECT p.number AS pr, p.base_sha AS base, r.github_id AS run_id,
                    a.number AS attempt, j.github_id AS job_id, r.workflow_id,
                    r.workflow_path, l.workflow_digest, r.event, l.provenance,
                    l.complete AS inventory_complete,
                    a.status AS attempt_status, a.conclusion AS attempt_conclusion,
                    j.name, j.configuration, j.status, j.conclusion, j.started_at,
                    j.log_status, j.log_scope, o.fingerprint_version AS version,
                    o.fingerprint, o.category, c.step_number AS step
                FROM pr_revisions p JOIN pr_attempts l ON l.revision_id=p.id
                JOIN attempts a ON a.id=l.attempt_id
                JOIN runs r ON r.id=a.run_id AND r.repository_id=p.repository_id
                JOIN jobs j ON j.attempt_id=a.id
                LEFT JOIN occurrences o ON o.job_id=j.id
                LEFT JOIN comparison_job_contexts c
                    USING (job_id, fingerprint_version, fingerprint)
                WHERE p.id IN ({placeholders})
                ORDER BY p.number, r.github_id, a.number, j.github_id,
                         o.fingerprint_version, o.fingerprint LIMIT ?""",
                (*[row["id"] for row in revisions], MAX_OBSERVATIONS + 1),
            ).fetchall()
        capped = len(rows) > MAX_OBSERVATIONS
        return (
            [
                Revision(
                    row["number"],
                    row["head_sha"],
                    row["base_sha"],
                    row["observed_at"],
                    bool(row["complete"]) and not capped,
                )
                for row in revisions
            ],
            [Observation(**dict(row)) for row in rows[:MAX_OBSERVATIONS]],
            capped,
        )

    def comparison_cache(
        self, repo: Repository, run: int, attempt: int, sha: str
    ) -> dict[int, list[dict[str, Any]]]:
        if not self.path.exists():
            return {}
        with self._connection() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            context = (
                "LEFT JOIN comparison_job_contexts c USING "
                "(job_id, fingerprint_version, fingerprint)"
                if version >= 3
                else ""
            )
            step = "c.step_number" if version >= 3 else "NULL"
            rows = db.execute(
                f"""SELECT j.github_id, j.configuration, j.conclusion, j.log_status,
                    j.log_scope,
                    j.evidence_rank, o.fingerprint, o.category, {step} AS step
                FROM repositories p JOIN runs r ON r.repository_id=p.id
                JOIN attempts a ON a.run_id=r.id JOIN jobs j ON j.attempt_id=a.id
                JOIN occurrences o ON o.job_id=j.id {context}
                WHERE p.github_id=? AND p.visibility=? AND r.github_id=? AND a.number=?
                    AND a.head_sha=? AND o.fingerprint_version=? LIMIT ?""",
                (
                    repo.github_id,
                    repo.visibility,
                    run,
                    attempt,
                    sha,
                    FINGERPRINT_VERSION,
                    MAX_OBSERVATIONS + 1,
                ),
            ).fetchall()
        cached: dict[int, list[dict[str, Any]]] = {}
        if len(rows) <= MAX_OBSERVATIONS:
            for row in rows:
                cached.setdefault(row["github_id"], []).append(dict(row))
        return cached

    @staticmethod
    def _save_attempt(db: sqlite3.Connection, repo: int, record: AttemptRecord) -> None:
        db.execute(
            """INSERT INTO runs(repository_id, github_id, workflow_id, workflow_path,
                                branch, event, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(repository_id, github_id) DO UPDATE SET
            workflow_id=coalesce(runs.workflow_id, excluded.workflow_id),
            workflow_path=coalesce(runs.workflow_path, excluded.workflow_path),
            branch=coalesce(runs.branch, excluded.branch),
            event=coalesce(runs.event, excluded.event),
            created_at=coalesce(runs.created_at, excluded.created_at)""",
            (
                repo,
                record.run_id,
                record.workflow_id,
                record.workflow_path,
                record.branch,
                record.event,
                record.created_at,
            ),
        )
        run = db.execute(
            "SELECT id FROM runs WHERE repository_id=? AND github_id=?",
            (repo, record.run_id),
        ).fetchone()[0]
        db.execute(
            """INSERT INTO attempts(run_id, number, head_sha, referenced_workflows,
                                    status, conclusion, started_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(run_id, number) DO UPDATE SET
            head_sha=coalesce(attempts.head_sha, excluded.head_sha),
            referenced_workflows=coalesce(attempts.referenced_workflows,
                                          excluded.referenced_workflows),
            status=CASE WHEN attempts.status='completed' THEN attempts.status
                        ELSE coalesce(excluded.status, attempts.status) END,
            conclusion=coalesce(attempts.conclusion, excluded.conclusion),
            started_at=coalesce(attempts.started_at, excluded.started_at)""",
            (
                run,
                record.number,
                record.head_sha,
                record.referenced_workflows,
                record.status,
                record.conclusion,
                record.started_at,
            ),
        )
        attempt = db.execute(
            "SELECT id, head_sha FROM attempts WHERE run_id=? AND number=?",
            (run, record.number),
        ).fetchone()
        if record.head_sha and attempt["head_sha"] != record.head_sha:
            raise HistoryError("Conflicting commit for a stored workflow attempt.")
        for job in record.jobs:
            before = db.execute(
                "SELECT id, evidence_rank FROM jobs WHERE attempt_id=? AND github_id=?",
                (attempt["id"], job.github_id),
            ).fetchone()
            db.execute(
                """INSERT INTO jobs(attempt_id, github_id, started_at, name,
                    configuration, status, conclusion, log_status, log_scope,
                    evidence_rank) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(attempt_id, github_id) DO UPDATE SET
                started_at=coalesce(jobs.started_at, excluded.started_at),
                name=coalesce(jobs.name, excluded.name),
                configuration=coalesce(jobs.configuration, excluded.configuration),
                status=CASE WHEN jobs.status='completed' THEN jobs.status
                            ELSE coalesce(excluded.status, jobs.status) END,
                conclusion=coalesce(jobs.conclusion, excluded.conclusion),
                log_status=CASE WHEN excluded.evidence_rank > jobs.evidence_rank
                                THEN excluded.log_status ELSE jobs.log_status END,
                log_scope=CASE WHEN excluded.evidence_rank > jobs.evidence_rank
                               THEN excluded.log_scope ELSE jobs.log_scope END,
                evidence_rank=max(jobs.evidence_rank, excluded.evidence_rank)""",
                (
                    attempt["id"],
                    job.github_id,
                    job.started_at,
                    job.name,
                    job.configuration,
                    job.status,
                    job.conclusion,
                    job.log_status,
                    job.log_scope,
                    job.rank,
                ),
            )
            if not job.signatures:
                continue
            job_id = db.execute(
                "SELECT id FROM jobs WHERE attempt_id=? AND github_id=?",
                (attempt["id"], job.github_id),
            ).fetchone()[0]
            if before is not None and job.rank > before["evidence_rank"]:
                db.execute(
                    "DELETE FROM occurrences WHERE job_id=? AND fingerprint_version=?",
                    (job_id, FINGERPRINT_VERSION),
                )
            elif db.execute(
                "SELECT 1 FROM occurrences WHERE job_id=? AND fingerprint_version=?",
                (job_id, FINGERPRINT_VERSION),
            ).fetchone():
                continue
            db.executemany(
                """INSERT INTO occurrences(job_id, fingerprint_version, fingerprint,
                                           category) VALUES (?, ?, ?, ?)""",
                [
                    (job_id, FINGERPRINT_VERSION, digest, category)
                    for digest, category in job.signatures
                ],
            )

    def query(
        self,
        *,
        repo: str | None = None,
        category: str | None = None,
        since: int | None = None,
        until: int | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        clauses = ["1"]
        args: list[str | int] = []
        for column, op, value in (
            ("r.slug", "=", repo),
            ("o.category", "=", category),
            ("j.started_at", ">=", since),
            ("j.started_at", "<", until),
        ):
            if value is not None:
                clauses.append(f"{column} {op} ?")
                args.append(value)
        where = " AND ".join(clauses)
        args.append(limit if limit is not None else -1)
        with self._connection() as db:
            rows = db.execute(
                f"""SELECT r.github_id AS repository_id, r.slug AS repository,
                    o.fingerprint_version, o.fingerprint, o.category,
                    min(j.started_at) AS first_seen, max(j.started_at) AS last_seen,
                    count(*) AS occurrence_count, count(DISTINCT a.run_id) AS run_count
                FROM occurrences o JOIN jobs j ON j.id=o.job_id
                JOIN attempts a ON a.id=j.attempt_id JOIN runs n ON n.id=a.run_id
                JOIN repositories r ON r.id=n.repository_id
                WHERE {where}
                GROUP BY r.id, o.fingerprint_version, o.fingerprint, o.category
                ORDER BY last_seen DESC, repository, repository_id,
                         o.fingerprint_version, o.fingerprint, o.category LIMIT ?""",
                args,
            )
            return [dict(row) for row in rows]

    def prune(self, before: int, *, dry_run: bool) -> dict[str, int]:
        # Keep undated observations and avoid deleting a parent with retained jobs.
        jobs = "started_at < ?"
        attempts = (
            "started_at < ? AND NOT EXISTS "
            "(SELECT 1 FROM jobs WHERE attempt_id=attempts.id "
            "AND (started_at IS NULL OR started_at >= ?))"
        )
        runs = (
            "created_at < ? AND NOT EXISTS (SELECT 1 FROM attempts "
            "WHERE run_id=runs.id AND (started_at IS NULL OR started_at >= ? "
            "OR EXISTS (SELECT 1 FROM jobs WHERE attempt_id=attempts.id "
            "AND (started_at IS NULL OR started_at >= ?))))"
        )
        outcomes = {}
        with self._connection(write=not dry_run) as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if not dry_run and version >= 2:
                # Removing a sibling must not make an ambiguous report comparable.
                db.execute(
                    """UPDATE test_reports SET context_conflict=1
                    WHERE context_conflict=0 AND job_id IN (
                        SELECT sibling.id FROM jobs removed JOIN jobs sibling
                        ON sibling.attempt_id=removed.attempt_id
                           AND sibling.name=removed.name
                        WHERE removed.started_at < ?
                          AND (sibling.started_at IS NULL OR sibling.started_at >= ?)
                    )""",
                    (before, before),
                )
            for table, condition, params in (
                ("jobs", jobs, (before,)),
                ("attempts", attempts, (before, before)),
                ("runs", runs, (before, before, before)),
            ):
                outcomes[table] = int(
                    db.execute(
                        f"SELECT count(*) FROM {table} WHERE {condition}", params
                    ).fetchone()[0]
                )
                if not dry_run:
                    db.execute(f"DELETE FROM {table} WHERE {condition}", params)
            if version >= 3:
                if dry_run:
                    # A deleted attempt also removes its PR links. Reuse the
                    # attempt predicate when predicting orphaned revisions.
                    outcomes["pr_revisions"] = int(
                        db.execute(
                            f"""SELECT count(*) FROM pr_revisions
                            WHERE observed_at < ? AND NOT EXISTS
                            (SELECT 1 FROM pr_attempts
                             JOIN attempts ON attempts.id=pr_attempts.attempt_id
                             WHERE revision_id=pr_revisions.id
                             AND ({attempts}) IS NOT TRUE)""",
                            (before, before, before),
                        ).fetchone()[0]
                    )
                else:
                    outcomes["pr_revisions"] = db.execute(
                        """DELETE FROM pr_revisions WHERE observed_at < ?
                        AND NOT EXISTS (SELECT 1 FROM pr_attempts
                                        WHERE revision_id=pr_revisions.id)""",
                        (before,),
                    ).rowcount
        return outcomes

    def forget(self, repo: str) -> int:
        with self._connection(write=True) as db:
            rows = db.execute(
                "SELECT id FROM repositories WHERE slug=?", (repo,)
            ).fetchall()
            if len(rows) > 1:
                raise HistoryError("Repository name is ambiguous. Use --repo-id.")
            if not rows:
                return 0
            db.execute("DELETE FROM repositories WHERE id=?", (rows[0]["id"],))
            return 1

    def forget_id(self, github_id: int) -> int:
        with self._connection(write=True) as db:
            return db.execute(
                "DELETE FROM repositories WHERE github_id=?", (github_id,)
            ).rowcount

    def import_test_results(
        self, manifest: TestManifest, *, allow_private: bool = False
    ) -> None:
        with self._connection(write=True, minimum_version=2) as db:
            job = db.execute(
                """SELECT j.id, j.configuration, r.visibility FROM jobs j
                JOIN attempts a ON a.id=j.attempt_id JOIN runs n ON n.id=a.run_id
                JOIN repositories r ON r.id=n.repository_id
                WHERE r.github_id=? AND n.workflow_id=? AND n.github_id=?
                  AND a.number=? AND j.github_id=? AND a.head_sha=?""",
                (
                    manifest.repository_id,
                    manifest.workflow_id,
                    manifest.run_id,
                    manifest.attempt,
                    manifest.job_id,
                    manifest.head_sha,
                ),
            ).fetchone()
            if job is None:
                raise HistoryError(
                    "No saved job matches the manifest identity and commit."
                )
            if job["visibility"] != "public" and not allow_private:
                raise HistoryError(
                    "Use --allow-private-history to import non-public results."
                )
            if job["configuration"] is None:
                raise HistoryError(
                    "Saved job configuration is unavailable; step cannot be verified."
                )
            try:
                steps = json.loads(job["configuration"])["steps"]
                known = any(step[0] == manifest.step_number for step in steps)
            except (ValueError, TypeError, IndexError, KeyError):
                raise HistoryError("Saved job configuration is invalid.") from None
            if not known:
                raise HistoryError("Manifest step is absent from the saved job.")

            db.execute(
                """INSERT INTO test_reports(job_id, step_number, manifest_version,
                     context_digest, complete) VALUES (?, ?, 1, ?, ?)
                ON CONFLICT(job_id, step_number) DO UPDATE SET
                    complete=min(test_reports.complete, excluded.complete),
                    context_conflict=(test_reports.context_conflict OR
                        test_reports.context_digest <> excluded.context_digest)""",
                (
                    job["id"],
                    manifest.step_number,
                    manifest.context_digest,
                    manifest.complete,
                ),
            )
            report = db.execute(
                "SELECT id FROM test_reports WHERE job_id=? AND step_number=?",
                (job["id"], manifest.step_number),
            ).fetchone()[0]
            db.executemany(
                """INSERT INTO test_outcomes(report_id, test_id, outcome)
                VALUES (?, ?, ?) ON CONFLICT(report_id, test_id) DO UPDATE SET
                outcome=CASE WHEN test_outcomes.outcome=excluded.outcome
                             THEN test_outcomes.outcome ELSE 'ambiguous' END""",
                [(report, test, outcome) for test, outcome in manifest.results],
            )

    @contextmanager
    def test_results(
        self,
        *,
        repo: str | None = None,
        workflow: str | None = None,
        test_id: str | None = None,
        since: int | None = None,
        until: int | None = None,
    ) -> Iterator[Iterable[sqlite3.Row]]:
        conditions = ["1"]
        values: list[int | str] = []
        for condition, value in (
            ("r.slug=?", repo),
            ("n.workflow_path=?", workflow),
            ("o.test_id=?", test_id),
            ("j.started_at>=?", since),
            ("j.started_at<?", until),
        ):
            if value is not None:
                conditions.append(condition)
                values.append(value)
        where = " AND ".join(conditions)
        with self._connection(minimum_version=2) as db:
            yield db.execute(
                f"""SELECT r.github_id AS repository_id, r.slug AS repository,
                    n.github_id AS run_id, n.workflow_id, n.workflow_path, n.event,
                    a.number AS attempt, a.head_sha, a.referenced_workflows,
                    a.status AS attempt_status, a.conclusion AS attempt_conclusion,
                    j.github_id AS job_id, j.started_at, j.name AS job_name,
                    j.configuration, j.status AS job_status,
                    j.conclusion AS job_conclusion, t.id AS report_id,
                    t.step_number, t.context_digest, t.context_conflict,
                    t.complete, o.test_id, o.outcome,
                    (SELECT count(*) FROM jobs sibling
                     WHERE sibling.attempt_id=j.attempt_id AND sibling.name=j.name)
                     AS job_name_count
                FROM test_outcomes o JOIN test_reports t ON t.id=o.report_id
                JOIN jobs j ON j.id=t.job_id JOIN attempts a ON a.id=j.attempt_id
                JOIN runs n ON n.id=a.run_id JOIN repositories r ON r.id=n.repository_id
                WHERE {where}
                ORDER BY repository_id, workflow_id, head_sha, o.test_id,
                         run_id, attempt, job_id, step_number""",
                values,
            )
