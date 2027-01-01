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
import re
import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest
from typer.testing import CliRunner

from failmatrix import flaky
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


@pytest.mark.parametrize("name", ["GH_TOKEN", "GITHUB_TOKEN"])
def test_manifest_ignores_blank_tokens(tmp_path, monkeypatch, name):
    other = "GITHUB_TOKEN" if name == "GH_TOKEN" else "GH_TOKEN"
    monkeypatch.delenv(other, raising=False)
    monkeypatch.setenv(name, " ")
    data = payload(attempt(1, "success"), "passed", test="test_api.py::test_case[a b]")
    manifest(tmp_path, data)


@pytest.mark.parametrize("name", ["GH_TOKEN", "GITHUB_TOKEN"])
def test_manifest_rejects_trimmed_token(tmp_path, monkeypatch, name):
    other = "GITHUB_TOKEN" if name == "GH_TOKEN" else "GH_TOKEN"
    monkeypatch.delenv(other, raising=False)
    monkeypatch.setenv(name, "  fixture-value\n")
    data = payload(attempt(1, "success"), "passed")
    data["context"]["selector"] = "pytest -k fixture-value"
    with pytest.raises(HistoryError, match="invalid or sensitive text"):
        manifest(tmp_path, data)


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


@pytest.mark.parametrize(
    "first_complete,second_complete",
    [(True, True), (True, False), (False, True), (False, False)],
)
def test_reimport_preserves_incomplete_reports(
    tmp_path, first_complete, second_complete
):
    path = tmp_path / "history.db"
    store = SQLiteStore(path)
    record = attempt(1, "success")
    store.save(REPO, [record])
    data = payload(record, "passed")
    data["complete"] = first_complete
    store.import_test_results(manifest(tmp_path, data))
    data["complete"] = second_complete
    store.import_test_results(manifest(tmp_path, data))
    expected = int(first_complete and second_complete)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT complete FROM test_reports").fetchall() == [
            (expected,)
        ]
        assert db.execute("SELECT outcome FROM test_outcomes").fetchall() == [
            ("passed",)
        ]

    data["complete"] = True
    store.import_test_results(manifest(tmp_path, data))
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT complete FROM test_reports").fetchall() == [
            (expected,)
        ]
        assert db.execute("SELECT outcome FROM test_outcomes").fetchall() == [
            ("passed",)
        ]


def test_incomplete_conflicting_reimport_remains_ambiguous(tmp_path):
    path = tmp_path / "history.db"
    store = SQLiteStore(path)
    record = attempt(1, "success")
    store.save(REPO, [record])
    data = payload(record, "passed")
    data["complete"] = True
    original = manifest(tmp_path, data)
    store.import_test_results(original)
    data["complete"] = False
    data["results"][0]["outcome"] = "failed"
    store.import_test_results(manifest(tmp_path, data))
    store.import_test_results(original)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT complete FROM test_reports").fetchall() == [(0,)]
        assert db.execute("SELECT outcome FROM test_outcomes").fetchall() == [
            ("ambiguous",)
        ]
    (result,) = evaluate(store)
    assert result["verified_failures"] == result["verified_passes"] == 0
    assert result["excluded"]


@pytest.mark.parametrize("step_number", [2, 999999])
def test_import_rejects_unverifiable_step_configuration(tmp_path, step_number):
    path = tmp_path / "history.db"
    store = SQLiteStore(path)
    record = attempt(1, "success")
    job = replace(record.jobs[0], configuration=None)
    record = replace(record, jobs=(job,))
    store.save(REPO, [record])
    data = payload(record, "passed")
    data["step_number"] = step_number
    with pytest.raises(
        HistoryError,
        match=r"^Saved job configuration is unavailable; step cannot be verified\.$",
    ):
        store.import_test_results(manifest(tmp_path, data))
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


@pytest.fixture
def flaky_store(tmp_path):
    store = SQLiteStore(tmp_path / "history.db")
    record = attempt(1, "failure")
    store.save(REPO, [record])
    store.import_test_results(manifest(tmp_path, payload(record, "failed")))
    return store


def test_flaky_markdown_preserves_literal_test_identity_and_links_job(flaky_store):
    result = CliRunner().invoke(
        app, ["flaky", "--db", str(flaky_store.path), "--format", "markdown"]
    )
    assert result.exit_code == 0, result.output
    assert f"`{TEST}`" in result.stdout
    assert (
        "[Job 201](https://github.com/org/repo/actions/runs/100/job/201)"
        in result.stdout
    )


def run_flaky_for_test(tmp_path, test_id, output_format):
    store = SQLiteStore(tmp_path / "history.db")
    record = attempt(1, "failure")
    store.save(REPO, [record])
    data = payload(record, "failed", test=test_id)
    store.import_test_results(manifest(tmp_path, data))
    args = ["flaky", "--db", str(store.path), "--format", output_format]
    result = CliRunner().invoke(app, [*args, "--test", test_id])
    assert result.exit_code == 0, result.output
    return result.stdout


@pytest.mark.parametrize(
    ("parameter", "min_delimiter"),
    [("visit www.example.org", 1), ("use `one` or ``two`` at www.example.org", 3)],
)
def test_flaky_markdown_keeps_domains_literal(tmp_path, parameter, min_delimiter):
    test_id = f"suite.py::test[{parameter}]"
    stdout = run_flaky_for_test(tmp_path, test_id, "markdown")
    # A matching pair of longer backtick runs keeps the whole ID in one code span.
    delimiter = rf"(?<!`)(`{{{min_delimiter},}})"
    assert re.search(delimiter + r" ?" + re.escape(test_id) + r" ?\1(?!`)", stdout)


@pytest.mark.parametrize("output_format", ["terminal", "markdown"])
def test_flaky_preserves_repeated_spaces_in_test_parameter(tmp_path, output_format):
    test_id = "suite.py::test[express  delivery]"
    stdout = run_flaky_for_test(tmp_path, test_id, output_format)
    assert "express  delivery" in stdout


@pytest.mark.parametrize("output_format", ["terminal", "markdown"])
def test_flaky_omits_unsafe_urls_and_normalizes_labels(
    flaky_store, monkeypatch, output_format
):
    (item,) = evaluate(flaky_store)
    item["test_id"] = "suite\r\n\t  case"
    unsafe_urls = ["https://example.org/job/201", "https://github.com/org/../job/202"]
    sample = item["evidence"][0]
    item["evidence"] = [
        dict(sample, job_url=unsafe_urls[0]),
        dict(sample, job_id=202, attempt=2, outcome="passed", job_url=unsafe_urls[1]),
    ]
    monkeypatch.setattr("failmatrix.flaky_cli.detect", lambda rows: [item])

    result = CliRunner().invoke(
        app, ["flaky", "--db", str(flaky_store.path), "--format", output_format]
    )
    assert result.exit_code == 0, result.output
    for url in unsafe_urls:
        assert url not in result.stdout
    assert "suite case" in result.stdout
    lines = result.stdout.splitlines()
    prefix = "- " if output_format == "markdown" else "  "
    assert f"{prefix}failed: Job 201 (attempt 1)" in lines
    assert f"{prefix}passed: Job 202 (attempt 2)" in lines


@pytest.mark.parametrize(
    ("options", "message"),
    [
        (["--format", "xml"], "Use terminal, markdown, or json."),
        (
            ["--since", "2026-01-03", "--until", "2026-01-02"],
            "--until must follow --since",
        ),
        (
            ["--since", "2026-01-02", "--until", "2026-01-02"],
            "--until must follow --since",
        ),
    ],
)
def test_flaky_rejects_invalid_options(tmp_path, options, message):
    result = CliRunner().invoke(
        app, ["flaky", "--db", str(tmp_path / "history.db"), *options]
    )
    assert result.exit_code == 2
    plain_stderr = re.sub(r"\x1b\[[0-9;]*m", "", result.stderr)
    assert message in plain_stderr


@pytest.mark.parametrize("schema_one", [False, True], ids=["uninitialized", "schema-1"])
def test_flaky_requires_initialized_test_result_schema(
    tmp_path, monkeypatch, schema_one
):
    path = tmp_path / "history.db"
    if schema_one:
        with monkeypatch.context() as patch:
            patch.setattr(storage, "_MIGRATIONS", storage._MIGRATIONS[:1])
            SQLiteStore(path).initialize()
    result = CliRunner().invoke(app, ["flaky", "--db", str(path)])
    assert result.exit_code == 1
    assert "history init" in result.stderr


@pytest.mark.parametrize("output_format", ["terminal", "markdown", "json"])
def test_flaky_empty_results(tmp_path, output_format):
    path = tmp_path / "history.db"
    SQLiteStore(path).initialize()
    result = CliRunner().invoke(
        app, ["flaky", "--db", str(path), "--format", output_format]
    )
    assert result.exit_code == 0, result.output
    if output_format == "json":
        report = json.loads(result.stdout)
        assert report["schema_version"] == 1
        assert report["results"] == []
    else:
        assert "No imported test outcomes match these filters." in result.stdout


def observation(**overrides):
    """One test outcome row as ``SQLiteStore.test_results`` yields it."""
    row = {
        "repository_id": REPO.github_id,
        "repository": REPO.slug,
        "workflow_id": 10,
        "workflow_path": ".github/workflows/test.yml",
        "head_sha": SHA,
        "test_id": TEST,
        "run_id": 100,
        "attempt": 1,
        "job_id": 201,
        "step_number": 2,
        "outcome": "failed",
        "context_conflict": 0,
        "attempt_status": "completed",
        "attempt_conclusion": "failure",
        "job_status": "completed",
        "job_conclusion": "failure",
        "job_name_count": 1,
        "event": "push",
        "job_name": "tests (3.11)",
        "configuration": json.dumps(
            {
                "group": 1,
                "labels": ["ubuntu-latest"],
                "steps": [[1, "Checkout", "success"], [2, "pytest", "failure"]],
            }
        ),
        "referenced_workflows": "[]",
        "started_at": DATE,
        "context_digest": "c" * 64,
        "report_id": 1,
        "complete": 0,
    }
    row.update(overrides)
    return row


def test_ambiguous_job_names_are_excluded():
    rows = [
        observation(job_name_count=2),
        observation(
            job_name_count=2, report_id=2, job_id=202, attempt=2, outcome="passed"
        ),
    ]
    (result,) = detect(rows)
    assert result["excluded"] == {"ambiguous job name": 2}
    assert result["verified_passes"] == result["verified_failures"] == 0
    assert result["failure_frequency"] is None
    assert result["verdict"] == "insufficient_evidence"
    assert result["evidence"] == []


@pytest.mark.parametrize("prior_result", ["failure", "cancelled"])
def test_non_comparable_prior_step_outcomes_are_excluded(prior_result):
    steps = [[1, "Checkout", prior_result], [2, "pytest", "failure"]]
    row = observation(
        configuration=json.dumps(
            {"group": 1, "labels": ["ubuntu-latest"], "steps": steps}
        )
    )
    (result,) = detect([row])
    assert result["excluded"] == {"test step did not execute in a comparable setup": 1}
    assert result["verified_passes"] == result["verified_failures"] == 0
    assert result["failure_frequency"] is None
    assert result["verdict"] == "insufficient_evidence"
    assert result["evidence"] == []


@pytest.mark.parametrize(
    "configuration",
    ["{not json", json.dumps({"group": 1, "labels": []})],
    ids=["malformed-json", "missing-steps"],
)
def test_invalid_saved_configuration_is_excluded(configuration):
    (result,) = detect([observation(configuration=configuration)])
    assert result["excluded"] == {"invalid saved execution metadata": 1}
    assert result["verified_passes"] == result["verified_failures"] == 0
    assert result["failure_frequency"] is None
    assert result["verdict"] == "insufficient_evidence"
    assert result["evidence"] == []


def test_observation_limit_raises_history_error(monkeypatch):
    monkeypatch.setattr(flaky, "_MAX_OBSERVATIONS", 1)
    rows = [
        observation(),
        observation(report_id=2, test_id="tests/test_cart.py::test_remove"),
    ]
    with pytest.raises(HistoryError, match="Too many test observations"):
        detect(rows)


def test_duplicate_samples_in_one_attempt_are_excluded():
    rows = [
        observation(job_id=201, outcome="failed"),
        observation(report_id=2, job_id=202, outcome="passed"),
    ]
    (result,) = detect(rows)
    assert result["excluded"] == {"ambiguous samples in one attempt": 2}
    assert result["verified_passes"] == result["verified_failures"] == 0
    assert result["failure_frequency"] is None
    assert result["verdict"] == "insufficient_evidence"
    assert result["evidence"] == []


@pytest.mark.parametrize(
    ("raw", "markdown", "expected"),
    [
        ("tests/a.py::test_\x1b[31mred\x1b[0m", False, "tests/a.py::test_red"),
        ("tests/a.py::test_\x1b[31mred\x1b[0m", True, "`tests/a.py::test_red`"),
        ("tests/a.py::test_\u202ebad", False, "tests/a.py::test_bad"),
        ("tests/a.py::test_\u202ebad", True, "`tests/a.py::test_bad`"),
        ("tests/a.py::test_\x07bell", False, "tests/a.py::test_bell"),
        ("tests/a.py::test_id[a  b]", False, "tests/a.py::test_id[a  b]"),
        ("tests/a.py::test_id[a  b]", True, "`tests/a.py::test_id[a  b]`"),
        ("tests/a.py::test_id[`val`]", False, "tests/a.py::test_id[`val`]"),
        ("tests/a.py::test_id[`val`]", True, "``tests/a.py::test_id[`val`]``"),
    ],
)
def test_render_test_id_sanitizes_ansi_and_invisible_chars(raw, markdown, expected):
    from failmatrix.flaky_cli import _render_test_id

    assert _render_test_id(raw, markdown=markdown) == expected


@pytest.mark.parametrize("output_format", ["terminal", "markdown"])
def test_flaky_cli_strips_ansi_and_bidi_from_rendered_test_ids(
    flaky_store, monkeypatch, output_format
):
    from failmatrix import flaky_cli

    dirty_id = "tests/a.py::test_\x1b[31mred\x1b[0m_\u202ebad"
    monkeypatch.setattr(
        flaky_cli,
        "detect",
        lambda _rows: [
            {
                "repository": REPO.slug,
                "test_id": dirty_id,
                "verdict": "recurring_failure",
                "confidence": "low",
                "verified_passes": 0,
                "verified_failures": 2,
                "explanation": "failed across runs",
                "excluded": {},
                "evidence": [],
            }
        ],
    )
    result = CliRunner().invoke(
        app, ["flaky", "--db", str(flaky_store.path), "--format", output_format]
    )
    assert result.exit_code == 0, result.stdout
    assert "\x1b" not in result.stdout
    assert "\u202e" not in result.stdout
    assert "tests/a.py::test_red_bad" in result.stdout
