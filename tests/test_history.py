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

import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from dataclasses import replace

import pytest
from typer.testing import CliRunner

from failmatrix import cli
from failmatrix.github import Attempt, Evidence, GitHubError, Job, Run, Target
from failmatrix.grouping import group_failures
from failmatrix.history import storage
from failmatrix.history.models import (
    HistoryError,
    Repository,
    project,
    repository_record,
)
from failmatrix.history.storage import SQLiteStore
from failmatrix.security import Redactor

REPO = Repository(123, "org/repo", "public")
URL = "https://github.com/org/repo/actions/runs/10"
SHA = "1" * 40
LOG = (
    "FAILED tests/test_cart.py::test_one - AssertionError: incorrect cart\n"
    "FAILED tests/test_cart.py::test_two - AssertionError: incorrect cart\n"
)
TOKEN = "test-private-secret"


def sample(log=LOG, status="downloaded", started="2026-01-02T01:00:00+01:00"):
    run = {
        "id": 10,
        "workflow_id": 11,
        "path": ".github/workflows/ci.yml",
        "head_sha": SHA,
        "status": "completed",
        "conclusion": "failure",
        "created_at": "2026-01-02T00:00:00Z",
    }
    base = {
        "status": "completed",
        "labels": ["ubuntu-latest"],
        "runner_group_id": 4,
        "started_at": started,
    }
    failed = Job(
        {
            **base,
            "id": 20,
            "name": "tests",
            "conclusion": "failure",
            "steps": [{"number": 1, "name": "Test", "conclusion": "failure"}],
        },
        status,
        log,
    )
    passed = Job(
        {
            **base,
            "id": 21,
            "name": "lint",
            "conclusion": "success",
            "steps": [{"number": 1, "name": "Lint", "conclusion": "success"}],
        }
    )
    return Evidence(
        Target(REPO.slug, "run", 10),
        runs=[
            Run(run, [Attempt(1, {**run, "run_started_at": started}, [failed, passed])])
        ],
    )


def records(evidence=None, redactor=None):
    evidence = evidence or sample()
    return list(project(evidence, group_failures(evidence)[1], redactor or Redactor()))


def select(db_path, sql):
    with closing(sqlite3.connect(db_path)) as db:
        return db.execute(sql).fetchall()


def test_replay_filters_reruns_and_repository_isolation(tmp_path):
    path = tmp_path / "history.sqlite"
    store = SQLiteStore(path)
    rows = records()
    for _ in range(2):
        store.save(REPO, rows)
    store.save(REPO, [replace(rows[0], number=2)])
    store.save(Repository(124, "other/repo", "public"), rows)
    store.save(Repository(REPO.github_id, "moved/repo", "public"), rows)

    assert not store.query(repo="org/repo")
    results = store.query(repo="MOVED/REPO", category="test")
    assert len(results) == 2
    assert {r["occurrence_count"] for r in results} == {2}
    assert {r["run_count"] for r in results} == {1}
    assert results[0]["first_seen"] == results[0]["last_seen"] == 1767312000000
    assert len(store.query(since=1767312000000)) == 4
    assert not store.query(until=1767312000000)
    assert not store.query(repo="x' OR 1=1 --")
    assert len(select(path, "SELECT id FROM jobs")) == 6

    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE occurrences SET fingerprint_version=2 WHERE job_id=1")
    assert {r["fingerprint_version"] for r in store.query()} == {1, 2}


def test_partial_retry_preserves_signatures_and_successful_configuration(tmp_path):
    path = tmp_path / "history.sqlite"
    store = SQLiteStore(path)
    weak = records(sample(log=None, status="unavailable", started=None))
    store.save(REPO, weak)
    assert not store.query()
    strong = records()
    store.save(REPO, strong)
    store.save(REPO, [replace(weak[0], jobs=weak[0].jobs[:1], status="in_progress")])
    assert len(store.query()) == 2
    jobs = select(path, "SELECT name, conclusion, log_status, configuration FROM jobs")
    assert jobs[0][2] == "downloaded"
    assert jobs[1][:3] == ("lint", "success", "not_requested")
    assert json.loads(jobs[1][3]) == {
        "group": 4,
        "labels": ["ubuntu-latest"],
        "steps": [[1, "Lint", "success"]],
    }


def test_projection_keeps_secrets_and_raw_evidence_out_of_sqlite(tmp_path):
    evidence = sample(LOG + f"\nAuthorization: Bearer {TOKEN}\nraw-log-sentinel")
    run = evidence.runs[0]
    run.metadata["head_branch"] = TOKEN
    run.metadata["html_url"] = "https://github.com/org/repo?sig=secret"
    run.attempts[0].jobs[0].metadata["name"] = "bad\u001b[31mname"
    run.attempts[0].jobs[0].metadata["labels"] = ["ghp_123456789abcdefghijklmnop"]
    path = tmp_path / "history.sqlite"
    SQLiteStore(path).save(REPO, records(evidence, Redactor(TOKEN)))
    for secret in (
        TOKEN,
        "raw-log-sentinel",
        "sig=secret",
        "incorrect cart",
        "ghp_123456789",
        "bad\u001b[31mname",
    ):
        assert secret.encode() not in path.read_bytes()
    assert select(path, "SELECT name, configuration FROM jobs WHERE github_id=20") == [
        (None, None)
    ]


@pytest.mark.parametrize("visibility", ["private", "internal"])
def test_private_history_requires_verified_opt_in(visibility):
    metadata = {
        "id": 123,
        "full_name": REPO.slug,
        "visibility": visibility,
        "private": True,
    }
    with pytest.raises(HistoryError, match="allow-private-history"):
        repository_record(metadata, Redactor(), False)
    assert repository_record(metadata, Redactor(), True).visibility == visibility
    with pytest.raises(HistoryError, match="could not be verified"):
        repository_record({**metadata, "visibility": None}, Redactor(), True)


def test_prune_preview_and_forget_preserve_undated_other_repository(tmp_path):
    path = tmp_path / "history.sqlite"
    store = SQLiteStore(path)
    store.save(REPO, records())
    other = Repository(124, "other/repo", "public")
    store.save(other, records(sample(started=None)))
    assert store.prune(1767398400000, dry_run=True) == {
        "pr_revisions": 0,
        "jobs": 2,
        "attempts": 1,
        "runs": 1,
    }
    assert len(store.query()) == 4
    assert store.prune(1767398400000, dry_run=False)["runs"] == 1
    assert {r["repository_id"] for r in store.query()} == {124}
    assert store.forget("OTHER/REPO") == 1
    assert not store.query()
    assert not select(path, "PRAGMA foreign_key_check")


def test_corruption_foreign_schema_and_failed_migration(tmp_path, monkeypatch):
    path = tmp_path / "history.sqlite"
    store = SQLiteStore(path)
    assert store.status() is None and not path.exists()
    path.write_bytes(b"not sqlite")
    with pytest.raises(HistoryError, match="unavailable or invalid"):
        store.initialize()
    assert path.read_bytes() == b"not sqlite"
    path.unlink()
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE unrelated(x)")
    with pytest.raises(HistoryError, match="not a FailMatrix"):
        store.initialize()
    path.unlink()
    store.save(REPO, records())
    (tmp_path / "bad.sql").write_text(
        "CREATE TABLE should_rollback(x);\nSELECT * FROM no_such_table;\n"
    )
    monkeypatch.setattr(storage, "_MIGRATIONS", (*storage._MIGRATIONS, "bad.sql"))
    monkeypatch.setattr(storage, "files", lambda _: tmp_path)
    with pytest.raises(HistoryError, match="unavailable or invalid"):
        store.initialize()
    assert select(path, "PRAGMA user_version") == [(len(storage._MIGRATIONS) - 1,)]
    assert not select(
        path, "SELECT name FROM sqlite_master WHERE name='should_rollback'"
    )
    assert len(select(path, "SELECT id FROM jobs")) == 2
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA user_version=99")
    with pytest.raises(HistoryError, match="newer"):
        store.status()


def test_writer_lock_and_reader_snapshot(tmp_path, monkeypatch):
    path = tmp_path / "history.sqlite"
    store = SQLiteStore(path)
    store.save(REPO, records())
    connect = sqlite3.connect

    def quick_connect(*args, **kwargs):
        return connect(*args, **(kwargs | {"timeout": 0.01}))

    monkeypatch.setattr(sqlite3, "connect", quick_connect)
    lock = connect(path, isolation_level=None)
    try:
        lock.execute("BEGIN IMMEDIATE")
        lock.execute("UPDATE repositories SET slug='uncommitted/repo'")
        assert store.query()[0]["repository"] == REPO.slug
        with pytest.raises(HistoryError, match="busy"):
            store.save(REPO, records())
    finally:
        lock.close()
    assert store.query()[0]["repository"] == REPO.slug


def test_process_exit_rolls_back_uncommitted_batch(tmp_path):
    path = tmp_path / "history.sqlite"
    store = SQLiteStore(path)
    store.save(REPO, records())
    script = """
import os, sys
from pathlib import Path
from failmatrix.history.storage import SQLiteStore
from failmatrix.history.models import Repository
store = SQLiteStore(Path(sys.argv[1]))
def die():
    os._exit(7)
    yield
store.save(Repository(999, 'org/lost', 'public'), die())
"""
    result = subprocess.run([sys.executable, "-c", script, str(path)], timeout=15)
    assert result.returncode == 7
    assert select(path, "SELECT github_id FROM repositories") == [(123,)]
    assert len(store.query()) == 2
    assert select(path, "PRAGMA integrity_check") == [("ok",)]


def test_conflicting_revision_rolls_back_batch_and_backup_restores(tmp_path):
    path = tmp_path / "history.sqlite"
    store = SQLiteStore(path)
    evidence = sample()
    evidence.runs[0].attempts[0].metadata["referenced_workflows"] = [
        {"path": "org/shared/.github/workflows/ci.yml@main", "sha": SHA}
    ]
    (record,) = records(evidence)
    store.save(REPO, [record])
    with pytest.raises(HistoryError, match="Conflicting commit"):
        store.save(
            REPO, [replace(record, number=2), replace(record, head_sha="2" * 40)]
        )
    assert len(select(path, "SELECT id FROM attempts")) == 1
    [[workflows]] = select(path, "SELECT referenced_workflows FROM attempts")
    assert json.loads(workflows)[0][1] == SHA
    backup = tmp_path / "backup.sqlite"
    with closing(sqlite3.connect(path)) as source:
        with closing(sqlite3.connect(backup)) as destination:
            source.backup(destination)
    assert SQLiteStore(backup).query() == store.query()
    assert not select(backup, "PRAGMA foreign_key_check")


@pytest.mark.parametrize(
    "args",
    [
        ["--repo", REPO.slug],
        ["prune", "--before", "2027-01-01", "--dry-run"],
        ["prune", "--before", "2027-01-01", "--confirm"],
        ["forget", REPO.slug, "--confirm"],
        ["forget", "--repo-id", "123", "--confirm"],
    ],
)
def test_cli_missing_history_reports_initialization_hint(tmp_path, args):
    path = tmp_path / "missing.sqlite"
    result = CliRunner().invoke(cli.app, ["history", "--db", str(path), *args])
    assert result.exit_code == 1
    assert result.stderr == (
        "History: Run history init or ingest --save-history first.\n"
    )
    assert not path.exists()


def test_cli_routes_filters_and_subcommands_without_implicit_storage(
    tmp_path, monkeypatch
):
    runner = CliRunner()
    path = tmp_path / "history.sqlite"
    monkeypatch.setattr(storage, "default_db", lambda: path)
    monkeypatch.setattr(cli.GitHubClient, "collect", lambda self, target: sample())
    called = []

    def repo(self, target):
        called.append(target)
        return {
            "id": 123,
            "full_name": REPO.slug,
            "private": False,
            "visibility": "public",
        }

    monkeypatch.setattr(cli.GitHubClient, "repository_metadata", repo)
    assert runner.invoke(cli.app, ["history", "status"]).exit_code == 0
    plain = runner.invoke(cli.app, ["ingest", "--anonymous", "--json", URL])
    assert plain.exit_code == 0 and not path.exists() and not called
    saved = runner.invoke(
        cli.app, ["ingest", "--anonymous", "--json", "--save-history", URL]
    )
    assert saved.exit_code == 0 and saved.stdout == plain.stdout and len(called) == 1
    history = runner.invoke(
        cli.app, ["history", "--repo", REPO.slug, "--format", "json"]
    )
    assert history.exit_code == 0
    assert len(json.loads(history.stdout)["failures"]) == 2
    assert (
        runner.invoke(cli.app, ["history", "prune", "--before", "2027-01-01"]).exit_code
        == 0
    )
    assert len(SQLiteStore(path).query()) == 2
    assert (
        runner.invoke(cli.app, ["history", "--repo", REPO.slug, "status"]).exit_code
        == 2
    )
    assert (
        runner.invoke(
            cli.app, ["history", "forget", "--repo-id", "123", "--confirm"]
        ).exit_code
        == 0
    )
    assert not SQLiteStore(path).query()


@pytest.mark.parametrize("problem", ["unknown", "private", "storage"])
def test_save_failure_preserves_cli_json_stdout(tmp_path, monkeypatch, problem):
    path = tmp_path / "history.sqlite"
    if problem == "storage":
        path.write_bytes(b"foreign file")

    def repo(self, target):
        if problem == "unknown":
            raise GitHubError("unexpected token value")
        return {
            "id": 123,
            "full_name": REPO.slug,
            "private": problem == "private",
            "visibility": "private" if problem == "private" else "public",
        }

    monkeypatch.setattr(cli.GitHubClient, "collect", lambda self, target: sample())
    monkeypatch.setattr(cli.GitHubClient, "repository_metadata", repo)
    res = CliRunner().invoke(
        cli.app,
        [
            "ingest",
            "--anonymous",
            "--json",
            "--save-history",
            "--history-db",
            str(path),
            URL,
        ],
    )
    assert res.exit_code == 1
    assert json.loads(res.stdout)["summary"]["failed_check_count"] == 1
    assert "History:" in res.stderr
    assert "unexpected token value" not in res.stderr
    if problem != "storage":
        assert not path.exists()


_SIBLING_REDACTED_LOG = (
    "FAILED tests/test_a.py::test_clean - AssertionError: expected 1 got 2\n"
    "FAILED tests/test_b.py::test_helper[token=abc] - ValueError: nope\n"
)


def test_clean_primary_signature_kept_with_redacted_sibling_test_id():
    from failmatrix.classification import Classification, classify_log
    from failmatrix.grouping import _supported
    from failmatrix.history import models as hmodels
    from failmatrix.security import REDACTED, Redactor

    cls = classify_log(_SIBLING_REDACTED_LOG, "downloaded", include_additional=True)
    assert cls.primary_test_id == "tests/test_a.py::test_clean"
    assert cls.fingerprint is not None
    assert hmodels._signatures(cls, Redactor()) == ((cls.fingerprint, "test"),)

    redacted_sibling = Classification(
        "downloaded",
        cls.category,
        cls.message,
        ("tests/test_a.py::test_clean", f"tests/test_b.py::test_helper[{REDACTED}]"),
        cls.exception_type,
        cls.stack_trace,
        fingerprint=cls.fingerprint,
        primary_test_id=cls.primary_test_id,
    )
    assert _supported(redacted_sibling)


@pytest.mark.parametrize("field", ["primary_test_id", "message", "stack_trace"])
def test_dirty_own_signature_field_is_excluded(field):
    from failmatrix.classification import Classification, classify_log
    from failmatrix.grouping import _supported
    from failmatrix.history import models as hmodels
    from failmatrix.security import REDACTED, Redactor

    redactor = Redactor()
    if field == "primary_test_id":
        cls = classify_log(
            "FAILED tests/test_b.py::test_helper[token=abc] - AssertionError: bad\n",
            "downloaded",
        )
        assert not _supported(
            Classification(
                "downloaded",
                "test",
                "AssertionError: bad",
                (f"tests/test_a.py::test_clean[{REDACTED}]",),
                "AssertionError",
                (),
                fingerprint="f" * 16,
                primary_test_id=f"tests/test_a.py::test_clean[{REDACTED}]",
            )
        )
    elif field == "message":
        cls = classify_log(
            "FAILED tests/test_a.py::test_clean - AssertionError: token=abc\n",
            "downloaded",
        )
    else:
        cls = Classification(
            "downloaded",
            "test",
            "AssertionError: bad",
            ("tests/test_a.py::test_clean",),
            "AssertionError",
            ('File "/tmp/token=abc/test_a.py", line 10',),
            fingerprint="f" * 16,
            primary_test_id="tests/test_a.py::test_clean",
        )
    assert hmodels._signatures(cls, redactor) == ()


def test_sqlite_stores_clean_primary_without_redacted_sibling_bytes(tmp_path):
    from failmatrix.classification import classify_log
    from failmatrix.security import REDACTED, Redactor

    redactor = Redactor()
    cls = classify_log(_SIBLING_REDACTED_LOG, "downloaded", include_additional=True)
    path = tmp_path / "history.sqlite"
    SQLiteStore(path).save(REPO, records(sample(log=_SIBLING_REDACTED_LOG), redactor))
    rows = SQLiteStore(path).query()
    assert len(rows) == 1
    assert rows[0]["fingerprint"] == cls.fingerprint
    raw_db = path.read_bytes()
    assert b"token=abc" not in raw_db
    assert REDACTED.encode("ascii") not in raw_db
