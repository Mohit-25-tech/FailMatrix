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
from contextlib import closing
from dataclasses import replace

import pytest
from typer.testing import CliRunner

from failmatrix.cli import app
from failmatrix.flaky import detect
from failmatrix.history import storage
from failmatrix.history.models import AttemptRecord, HistoryError, JobRecord, Repository
from failmatrix.history.storage import SQLiteStore
from failmatrix.history.test_results import read_manifest

REPO = Repository(123, "org/repo", "public")
TEST = "tests/test_cart.py::test_add[express delivery]"
SHA = "a" * 40
DATE = 1767312000000


def attempt(number, outcome, *, run=100, sha=SHA, refs="[]", labels=None):
    job = JobRecord(
        github_id=number + 200,
        started_at=DATE + number,
        name="tests (3.11)",
        configuration=json.dumps(
            {
                "group": 1,
                "labels": labels or ["ubuntu-latest"],
                "steps": [[1, "Checkout", "success"], [2, "pytest", outcome]],
            }
        ),
        status="completed",
        conclusion=outcome,
        log_status="unavailable",
        log_scope="job",
        rank=0,
        signatures=(),
    )
    return AttemptRecord(
        run_id=run,
        workflow_id=10,
        workflow_path=".github/workflows/test.yml",
        branch="main",
        event="push",
        created_at=DATE,
        number=number,
        head_sha=sha,
        referenced_workflows=refs,
        started_at=DATE + number,
        status="completed",
        conclusion=outcome,
        jobs=(job,),
    )


def payload(record, outcome, *, repo=REPO, test=TEST):
    return {
        "schema_version": 1,
        "repository_id": repo.github_id,
        "workflow_id": record.workflow_id,
        "run_id": record.run_id,
        "attempt": record.number,
        "job_id": record.jobs[0].github_id,
        "head_sha": record.head_sha,
        "step_number": 2,
        "context": {
            "runner_image": "ubuntu-24.04/20261201.1",
            "toolchain": "CPython 3.11.18",
            "dependency_digest": "b" * 64,
            "selector": "pytest tests",
        },
        "complete": False,
        "results": [{"test_id": test, "outcome": outcome}],
    }


def manifest(tmp_path, data):
    path = tmp_path / "results.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return read_manifest(path)


def evaluate(store, **filters):
    with store.test_results(**filters) as rows:
        return detect(rows)


def test_confidence_is_deterministic_and_duplicates_do_not_inflate_it(tmp_path):
    store = SQLiteStore(tmp_path / "history.db")
    states = ["failure", "success", "failure", "success"]
    for number, state in enumerate(states, 1):
        record = attempt(number, state)
        store.save(REPO, [record])
        data = payload(record, "failed" if state == "failure" else "passed")
        result = manifest(tmp_path, data)
        store.import_test_results(result)
        store.import_test_results(result)
        if number == 2:
            assert evaluate(store)[0]["confidence"] == "moderate"
    (result,) = evaluate(
        store,
        repo="ORG/REPO",
        workflow=".github/workflows/test.yml",
        test_id=TEST,
        since=DATE,
        until=DATE + 5,
    )
    assert (result["verified_passes"], result["verified_failures"]) == (2, 2)
    assert result["confidence"] == "high"
    assert result["verdict"] == "suspected_flaky"
    assert result["failure_frequency"] == 0.5
    assert result["evidence"][1]["attempt_url"].endswith("/runs/100/attempts/2")
    assert result["evidence"][1]["job_url"].endswith("/runs/100/job/202")
    assert not result["evidence"][1]["report_complete"]
    assert len(evaluate(store, until=DATE + 2)[0]["evidence"]) == 1
    assert not evaluate(store, test_id=TEST.replace("express", "standard"))
    assert not evaluate(store, workflow="other.yml")


@pytest.mark.parametrize(
    "mode", ["changed_sha", "labels", "missing_refs", "selector", "other_repo"]
)
def test_incompatible_or_unverified_executions_never_form_transitions(tmp_path, mode):
    store = SQLiteStore(tmp_path / "history.db")
    first, later = attempt(1, "failure"), attempt(2, "success")
    repo = REPO
    if mode == "changed_sha":
        later = replace(later, head_sha="c" * 40)
    if mode == "labels":
        later = attempt(2, "success", labels=["windows-latest"])
    if mode == "missing_refs":
        later = replace(later, referenced_workflows=None)
    if mode == "other_repo":
        repo = Repository(124, "another/repo", "public")
    store.save(REPO, [first])
    store.save(repo, [later])
    data = payload(later, "passed", repo=repo)
    if mode == "selector":
        data["context"]["selector"] = "pytest tests/test_cart.py"
    store.import_test_results(manifest(tmp_path, payload(first, "failed")))
    store.import_test_results(manifest(tmp_path, data))
    assert {entry["verdict"] for entry in evaluate(store)} == {"insufficient_evidence"}


def test_no_pass_inference_and_recurring_failure_distinct_runs(tmp_path):
    store = SQLiteStore(tmp_path / "history.db")
    failed = attempt(1, "failure")
    second = attempt(2, "success")
    store.save(REPO, [failed, second])
    assert evaluate(store) == []
    store.import_test_results(manifest(tmp_path, payload(failed, "failed")))
    (result,) = evaluate(store)
    assert result["verified_passes"] == 0
    assert result["verdict"] == "insufficient_evidence"
    another_run = attempt(1, "failure", run=101)
    store.save(REPO, [another_run])
    store.import_test_results(manifest(tmp_path, payload(another_run, "failed")))
    assert evaluate(store)[0]["verdict"] == "recurring_failure"


def test_pass_before_fail_is_not_a_flaky_transition(tmp_path):
    store = SQLiteStore(tmp_path / "history.db")
    first, second = attempt(1, "success"), attempt(2, "failure")
    store.save(REPO, [first, second])
    store.import_test_results(manifest(tmp_path, payload(first, "passed")))
    store.import_test_results(manifest(tmp_path, payload(second, "failed")))
    assert evaluate(store)[0]["verdict"] == "insufficient_evidence"


@pytest.mark.parametrize("conclusion", ["cancelled", "action_required", "timed_out"])
def test_non_execution_attempts_cannot_supply_test_evidence(tmp_path, conclusion):
    store = SQLiteStore(tmp_path / "history.db")
    blocked = replace(attempt(1, "failure"), conclusion=conclusion)
    later = attempt(2, "success")
    store.save(REPO, [blocked, later])
    store.import_test_results(manifest(tmp_path, payload(blocked, "failed")))
    store.import_test_results(manifest(tmp_path, payload(later, "passed")))
    results = evaluate(store)
    assert {result["verdict"] for result in results} == {"insufficient_evidence"}
    assert sum(result["verified_failures"] for result in results) == 0


@pytest.mark.parametrize("reason", ["outcome", "context"])
def test_conflicting_imports_remain_excluded(tmp_path, reason):
    path = tmp_path / "history.db"
    store = SQLiteStore(path)
    record = attempt(1, "failure")
    store.save(REPO, [record])
    data = payload(record, "failed")
    original = manifest(tmp_path, data)
    store.import_test_results(original)
    if reason == "outcome":
        data["results"][0]["outcome"] = "passed"
    else:
        data["context"]["toolchain"] = "CPython 3.12"
    store.import_test_results(manifest(tmp_path, data))
    store.import_test_results(original)
    (result,) = evaluate(store)
    assert result["verified_failures"] == result["verified_passes"] == 0
    assert result["excluded"]
    assert store.forget(REPO.slug) == 1
    with closing(sqlite3.connect(path)) as db:
        for table in ("test_reports", "test_outcomes"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0


def test_manifest_bounds_validation_and_sensitive_text(tmp_path, monkeypatch):
    path = tmp_path / "results.json"
    path.write_bytes(b" " * (1024 * 1024 + 1))
    with pytest.raises(HistoryError, match="byte limit"):
        read_manifest(path)
    path.write_text('{"repository_id":1,"repository_id":2}', encoding="utf-8")
    with pytest.raises(HistoryError, match="valid UTF-8 JSON"):
        read_manifest(path)
    data = payload(attempt(1, "failure"), "failed")
    monkeypatch.setenv("GH_TOKEN", "hidden-test-token")
    data["results"][0]["test_id"] = "suite.py::test_secret[hidden-test-token]"
    with pytest.raises(HistoryError, match="sensitive text"):
        manifest(tmp_path, data)


def test_import_requires_binding_and_private_consent(tmp_path):
    path = tmp_path / "history.db"
    store = SQLiteStore(path)
    record = attempt(1, "failure")
    private = replace(REPO, visibility="private")
    store.save(private, [record])
    result = manifest(tmp_path, payload(record, "failed"))
    with pytest.raises(HistoryError, match="No saved job"):
        store.import_test_results(
            replace(result, repository_id=999), allow_private=True
        )
    with pytest.raises(HistoryError, match="allow-private-history"):
        store.import_test_results(result)
    with pytest.raises(HistoryError, match="step is absent"):
        store.import_test_results(replace(result, step_number=3), allow_private=True)
    assert evaluate(store) == []
    store.import_test_results(result, allow_private=True)
    assert evaluate(store)[0]["verified_failures"] == 1
    store.prune(DATE + 5, dry_run=False)
    assert evaluate(store) == []


def test_legacy_database_and_offline_cli(tmp_path, monkeypatch):
    path = tmp_path / "history.db"
    store = SQLiteStore(path)
    migrations = storage._MIGRATIONS
    monkeypatch.setattr(storage, "_MIGRATIONS", migrations[:1])
    record = attempt(1, "failure")
    store.save(REPO, [record])
    monkeypatch.setattr(storage, "_MIGRATIONS", migrations)
    assert store.status() == 1
    assert store.query() == []
    runner = CliRunner()
    base = ["history", "--db", str(path)]
    data = payload(record, "failed")
    manifest(tmp_path, data)
    args = [*base, "import-test-results", str(tmp_path / "results.json")]
    assert runner.invoke(app, args).exit_code == 2
    old = runner.invoke(app, [*args, "--trust-source"])
    assert old.exit_code == 1 and "history init" in old.stderr
    assert runner.invoke(app, [*base, "init"]).exit_code == 0
    assert store.status() == len(migrations)
    assert runner.invoke(app, [*args, "--trust-source"]).exit_code == 0
    result = runner.invoke(app, ["flaky", "--db", str(path), "--format", "json"])
    assert result.exit_code == 0, result.output
    output = json.loads(result.stdout)
    assert output["results"][0]["verified_failures"] == 1
    assert output["results"][0]["evidence"][0]["provenance"].startswith(
        "trusted_source"
    )
    text = runner.invoke(app, ["flaky", "--db", str(path)])
    assert "1 failed / 1 explicit outcomes" in text.stdout
