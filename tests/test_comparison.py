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

import base64
import hashlib
import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from failmatrix import comparison_cli, comparison_collection, comparison_reporting
from failmatrix.cli import app
from failmatrix.comparison import LinkedAttempt, Observation, Revision, compare
from failmatrix.comparison_collection import collect
from failmatrix.github import GitHubClient
from failmatrix.history import storage
from failmatrix.history.models import AttemptRecord, HistoryError, JobRecord, Repository
from failmatrix.security import Redactor

REPO = Repository(12, "octo/shop", "public")
BASE = "a" * 40
FINGERPRINT = "d" * 64
TOKEN = "ghp_" + "Z" * 36
PREFIX = "/repos/octo/shop"
LOG = (Path(__file__).parent / "fixtures/pytest_failure.log").read_bytes()
WORKFLOW = b"jobs:\n  test:\n    runs-on: ubuntu-latest\n    steps: []\n"


def revision(pr, **changes):
    return replace(Revision(pr, str(pr) * 40, BASE, 1000 * pr, True), **changes)


def observation(pr, **changes):
    row = Observation(
        pr,
        BASE,
        100 + pr,
        1,
        200 + pr,
        13,
        ".github/workflows/ci.yml",
        "c" * 64,
        "pull_request",
        "github_pr_reference",
        True,
        "completed",
        "failure",
        "test",
        json.dumps(
            {
                "labels": ["ubuntu-latest"],
                "group": 1,
                "steps": [[1, "Set up", "success"], [2, "pytest -q", "failure"]],
            }
        ),
        "completed",
        "failure",
        1000 * pr,
        "downloaded",
        "job",
        1,
        FINGERPRINT,
        "test",
        2,
    )
    return replace(row, **changes)


def passing(pr, **changes):
    row = observation(pr)
    config = row.configuration.replace('"failure"', '"success"')
    return replace(
        row,
        configuration=config,
        attempt_conclusion="success",
        conclusion="success",
        log_status="not_requested",
        version=None,
        fingerprint=None,
        category=None,
        step=None,
        **changes,
    )


def test_shared_recurrent_and_deterministic():
    rows = [observation(1), observation(2), observation(1, attempt=2)]
    revisions = [revision(1), revision(2)]
    report = compare(REPO, [1, 2], revisions, rows, [])
    assert report == compare(REPO, [2, 1], revisions[::-1], rows[::-1], [])
    finding = report["findings"][0]
    assert finding["status"] == "shared"
    assert finding["recurring"] is True
    assert finding["occurrence_count"] == 3
    assert finding["first_seen"] == "1970-01-01T00:00:01Z"
    assert finding["last_seen"] == "1970-01-01T00:00:02Z"
    assert finding["signal"] == "test_or_source_diagnostic"


def test_reused_run_is_one_execution_even_with_multiple_jobs():
    first = observation(1)
    second = replace(first, job_id=301, name="other")
    rows = [first, second, replace(first, pr=2), replace(second, pr=2)]
    report = compare(REPO, [1, 2], [revision(1), revision(2)], rows, [])
    assert [item["status"] for item in report["findings"]] == [
        "insufficient_evidence"
    ] * 2
    assert [item["occurrence_count"] for item in report["findings"]] == [1, 1]


@pytest.mark.parametrize("reuse_run", [False, True])
def test_passing_peer_requires_independent_run_online_and_offline(tmp_path, reuse_run):
    failure = observation(1)
    peer = passing(2, run_id=failure.run_id, attempt=2) if reuse_run else passing(2)
    rows = [failure, peer]
    first = revision(1)
    revisions = [first, revision(2, head=first.head) if reuse_run else revision(2)]
    store = storage.SQLiteStore(tmp_path / "history.sqlite")
    for item, row in zip(revisions, rows, strict=True):
        signatures = ((FINGERPRINT, "test"),) if row.fingerprint else ()
        job = JobRecord(
            row.job_id,
            row.started_at,
            row.name,
            row.configuration,
            row.status,
            row.conclusion,
            row.log_status,
            row.log_scope,
            4 if signatures else 0,
            signatures,
        )
        attempt = AttemptRecord(
            row.run_id,
            row.workflow_id,
            row.workflow_path,
            "main",
            row.event,
            row.started_at,
            row.attempt,
            item.head,
            "[]",
            row.started_at,
            row.attempt_status,
            row.attempt_conclusion,
            (job,),
        )
        links = LinkedAttempt(
            attempt,
            row.workflow_digest,
            row.provenance,
            row.inventory_complete,
            {(row.job_id, FINGERPRINT): 2} if signatures else {},
        )
        store.save(REPO, [attempt], comparison=(item, [links]))

    online = compare(REPO, [1, 2], revisions, rows, [])
    saved_revisions, saved_rows, capped = store.comparison_rows(REPO, [1, 2], 2)
    offline = compare(REPO, [1, 2], saved_revisions, saved_rows, [], offline=True)
    assert not capped
    assert online["coverage"] == offline["coverage"]
    assert online["findings"] == offline["findings"]
    finding = online["findings"][0]
    assert finding["status"] == (
        "observed_in_one_pr" if reuse_run else "potentially_pr_specific"
    )
    assert finding["comparable_successful_step_prs"] == ([] if reuse_run else [2])
    assert finding["occurrence_count"] == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"base": "b" * 40},
        {"workflow_digest": "e" * 64},
        {"workflow_digest": None},
        {"version": 2},
        {"step": None},
        {"inventory_complete": False},
        {"attempt_conclusion": "action_required"},
        {"event": "pull_request_target"},
        {"configuration": None},
    ],
)
def test_different_or_unverified_context_is_not_shared(changes):
    report = compare(
        REPO,
        [1, 2],
        [revision(1), revision(2)],
        [observation(1), observation(2, **changes)],
        [],
    )
    assert len(report["findings"]) == 2
    assert {item["status"] for item in report["findings"]} == {"observed_in_one_pr"}


@pytest.mark.parametrize(
    "peers,complete,status",
    [
        ([passing(2)], True, "potentially_pr_specific"),
        ([passing(2)], False, "observed_in_one_pr"),
        ([], True, "observed_in_one_pr"),
        ([passing(2, workflow_digest=None)], True, "observed_in_one_pr"),
        (
            [observation(2, fingerprint=None, log_status="truncated")],
            True,
            "observed_in_one_pr",
        ),
        (
            [passing(2), observation(2, attempt=2, fingerprint=None)],
            True,
            "observed_in_one_pr",
        ),
        ([passing(2), passing(2, job_id=703)], True, "observed_in_one_pr"),
    ],
)
def test_specificity_requires_every_peer_to_cover_the_step(peers, complete, status):
    report = compare(
        REPO,
        [1, 2],
        [revision(1), revision(2, complete=complete)],
        [observation(1), *peers],
        [],
    )
    assert report["findings"][0]["status"] == status


@pytest.mark.parametrize("markdown", [True, False])
def test_render_lists_comparable_passing_step_prs(markdown):
    report = compare(
        REPO,
        [1, 3, 2],
        [revision(1), revision(2), revision(3)],
        [observation(1), passing(3), passing(2)],
        [],
    )
    assert report["findings"][0]["status"] == "potentially_pr_specific"
    rendered = comparison_reporting.render(report, markdown=markdown)
    assert (
        "Comparable passing step observed in #2, #3 "
        "(no individual test pass attested)." in rendered
    )


@pytest.mark.parametrize(
    "markdown,expected",
    [
        (True, r"#2 \# x, #\[y\]\(https\://example.com\)"),
        (False, "#2 # x, #[y](https://example.com)"),
    ],
)
def test_render_sanitizes_comparable_passing_step_prs(markdown, expected):
    report = compare(
        REPO,
        [1, 2],
        [revision(1), revision(2)],
        [observation(1), passing(2)],
        [],
    )
    finding = report["findings"][0]
    finding["comparable_successful_step_prs"] = ["2\n# x", "[y](https://example.com)"]
    rendered = comparison_reporting.render(report, markdown=markdown)
    line = next(
        row for row in rendered.splitlines() if row.startswith("Comparable passing")
    )
    assert line == (
        f"Comparable passing step observed in {expected} "
        "(no individual test pass attested)."
    )


@pytest.mark.parametrize("markdown", [True, False])
def test_render_omits_comparable_passing_line_without_peers(markdown):
    report = compare(
        REPO,
        [1, 2],
        [revision(1), revision(2)],
        [observation(1), observation(2, base="b" * 40)],
        [],
    )
    assert report["findings"]
    assert not any(
        item["comparable_successful_step_prs"] for item in report["findings"]
    )
    rendered = comparison_reporting.render(report, markdown=markdown)
    assert "Comparable passing step" not in rendered


def mock_github(
    *,
    conclusions=("failure", "failure"),
    blocked=None,
    private=False,
    rebase=False,
    unsupported=False,
    discovery_state=None,
    denied=None,
    invalid_fork=False,
    log=LOG,
    step_name="pytest -q",
):
    base = "b" * 40 if rebase else BASE
    requests = []
    numbers = {str(pr) * 40: pr for pr in (1, 2)}
    merges = {"e" * 40: 1, "f" * 40: 2}
    workflow_blob = hashlib.sha1(
        f"blob {len(WORKFLOW)}\0".encode() + WORKFLOW, usedforsecurity=False
    ).hexdigest()

    def response(request):
        path = request.url.path.removeprefix(PREFIX)
        requests.append(path)
        assert request.method == "GET" and request.url.host == "api.github.com"
        if path == denied:
            return httpx.Response(403)
        if path == "":
            return httpx.Response(
                200,
                json={
                    "id": 12,
                    "full_name": "octo/shop",
                    "private": private,
                    "visibility": "private" if private else "public",
                },
            )
        if path == "/pulls" and discovery_state is not None:
            assert request.url.params["state"] == discovery_state
            assert request.url.params["per_page"] == "2"
            return httpx.Response(200, json=[{"number": 2}, {"number": 1}])
        if path in {"/pulls/1", "/pulls/2"}:
            pr = int(path[-1])
            sha = str(pr) * 40
            return httpx.Response(
                200,
                json={
                    "number": pr,
                    "head": {"sha": sha, "repo": {"id": 20 + pr}},
                    "base": {"sha": base, "repo": {"id": 12}},
                    "merge_commit_sha": "ef"[pr - 1] * 40,
                },
            )
        if path == "/actions/runs":
            sha = request.url.params["head_sha"]
            if sha in numbers:
                return httpx.Response(200, json={"workflow_runs": []})
            pr = merges[sha]
            return httpx.Response(
                200,
                json={
                    "workflow_runs": [
                        {
                            "id": 100 + pr,
                            "head_sha": sha,
                            "event": "pull_request",
                            "pull_requests": []
                            if pr == 2
                            else [
                                {
                                    "number": pr,
                                    "head": {"sha": str(pr) * 40},
                                    "base": {"sha": base},
                                }
                            ],
                            "run_attempt": 1,
                            "workflow_id": 13,
                            "head_repository": {
                                "id": 999 if invalid_fork else (12 if pr == 2 else 21)
                            },
                            "status": "completed",
                            "path": ".github/workflows/ci.yml",
                            "conclusion": conclusions[pr - 1],
                        }
                    ]
                },
            )
        if path.startswith("/commits/"):
            pr = merges[path.rsplit("/", 1)[1]]
            return httpx.Response(
                200, json={"parents": [{"sha": base}, {"sha": str(pr) * 40}]}
            )
        if path == "/contents/.github/workflows/ci.yml":
            if unsupported and request.url.params["ref"] == "f" * 40:
                return httpx.Response(404)
            return httpx.Response(
                200,
                json={
                    "type": "file",
                    "encoding": "base64",
                    "sha": workflow_blob,
                    "content": base64.b64encode(WORKFLOW).decode(),
                },
            )
        if path in {f"/actions/runs/{run}/attempts/1/jobs" for run in (101, 102)}:
            pr = int(path.split("/")[3]) - 100
            outcome = conclusions[pr - 1]
            return httpx.Response(
                200,
                json={
                    "jobs": [
                        {
                            "id": 200 + pr,
                            "name": "test [linux]",
                            "labels": ["ubuntu-latest"],
                            "started_at": "2026-12-26T12:00:00Z",
                            "status": "completed",
                            "conclusion": outcome,
                            "steps": [
                                {
                                    "number": 1,
                                    "name": step_name,
                                    "conclusion": outcome,
                                },
                            ],
                        }
                    ]
                },
            )
        if path in {f"/actions/jobs/{job}/logs" for job in (201, 202)}:
            if blocked and str(blocked) in path:
                return httpx.Response(403, headers={"x-ratelimit-remaining": "0"})
            return httpx.Response(200, content=log + f"\nToken: {TOKEN}\n".encode())
        pytest.fail(f"Unexpected request path {path}")

    return httpx.MockTransport(response), requests


@pytest.mark.parametrize("state", ["open", "closed", "all"])
def test_discovery_state_cli(tmp_path, monkeypatch, state):
    transport, requests = mock_github(discovery_state=state)
    client = httpx.Client
    monkeypatch.setattr(
        comparison_cli.httpx, "Client", lambda **_: client(transport=transport)
    )
    args = ["compare", "--repo", REPO.slug, "--db", str(tmp_path / "history.sqlite")]
    result = CliRunner().invoke(
        app,
        [*args, "--anonymous", "--discover", "--state", state, "--limit", "2"],
    )
    assert result.exit_code == 0, (result.output, result.exception)
    assert requests.count("/pulls") == 1


@pytest.mark.parametrize(
    ("options", "message"),
    [
        (["--discover", "--state", "merged"], "open, closed, or all"),
        (["--discover", "--state", ""], "open, closed, or all"),
        (["--state", "open"], "requires --discover"),
        (["--pr", "1", "--pr", "2", "--state", "all"], "requires --discover"),
        (["--discover", "--offline", "--state", "closed"], "--offline"),
        (["--discover", "--offline", "--state", "all"], "--offline"),
    ],
)
def test_invalid_discovery_state_cli(monkeypatch, options, message):
    def unexpected_client(**kwargs):
        pytest.fail("Invalid state options should fail before opening a client")

    monkeypatch.setattr(comparison_cli.httpx, "Client", unexpected_client)
    result = CliRunner().invoke(app, ["compare", "--repo", REPO.slug, *options])
    assert result.exit_code == 2
    assert "--state" in result.stderr and message in result.stderr


def test_live_adapter_save_cache_and_offline_cli(tmp_path, monkeypatch):
    transport, requests = mock_github(discovery_state="all")
    client = httpx.Client
    monkeypatch.setattr(
        comparison_cli.httpx, "Client", lambda **_: client(transport=transport)
    )
    monkeypatch.setattr(comparison_cli, "github_token", lambda: TOKEN)
    path = tmp_path / "history.sqlite"
    common = ["compare", "--repo", REPO.slug, "--db", str(path)]
    args = [*common, "--discover", "--limit", "2", "--format", "json"]
    runner = CliRunner()
    result = runner.invoke(app, [*args, "--save-history"])
    assert result.exit_code == 0, (result.output, result.exception)
    output = json.loads(result.stdout)
    assert output["schema_version"] == 1
    assert output["findings"][0]["status"] == "shared"
    assert TOKEN not in result.output and TOKEN.encode() not in path.read_bytes()
    assert LOG[:50] not in path.read_bytes()
    assert sum(path.endswith("/logs") for path in requests) == 2

    cached = runner.invoke(app, args)
    assert cached.exit_code == 0, (cached.output, cached.exception)
    assert json.loads(cached.stdout)["findings"] == output["findings"]
    assert sum(path.endswith("/logs") for path in requests) == 2
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DELETE FROM comparison_job_contexts")
    enriched = runner.invoke(app, [*args, "--save-history"])
    assert enriched.exit_code == 0, (enriched.output, enriched.exception)
    assert json.loads(enriched.stdout)["findings"] == output["findings"]
    assert sum(path.endswith("/logs") for path in requests) == 4

    def no_network(*args, **kwargs):
        pytest.fail("Offline comparison attempted network or authentication")

    monkeypatch.setattr(comparison_cli, "github_token", no_network)
    monkeypatch.setattr(comparison_cli.httpx, "Client", no_network)
    offline = [*common, "--pr", "2", "--pr", "1", "--offline"]
    for format in ("json", "markdown", "terminal"):
        rendered = runner.invoke(app, [*offline, "--format", format])
        assert rendered.exit_code == 0, (rendered.output, rendered.exception)
        if format == "json":
            assert json.loads(rendered.stdout)["findings"] == output["findings"]
        else:
            assert "shared" in rendered.stdout
            assert (
                "https://github.com/octo/shop/actions/runs/101/job/201"
                in rendered.stdout
            )
        if format == "markdown":
            assert "[Job 201]" in rendered.stdout


@pytest.mark.parametrize(
    ("outcome", "error", "failures", "retained"),
    [
        ("timed_out", "TimeoutError: exceeded 60s", 1, 1),
        ("failure", "AssertionError: synthetic mismatch", 20, 16),
    ],
)
def test_retained_step_provenance_is_comparable_and_cached(
    tmp_path, outcome, error, failures, retained
):
    log = (
        "##[group]Run pytest -q\n##[endgroup]\n"
        + "".join(
            f"FAILED tests/synthetic_example.py::test_{index} - {error}\n"
            for index in range(failures)
        )
    ).encode()
    transport, requests = mock_github(
        conclusions=(outcome, outcome), log=log, step_name="Run pytest -q"
    )
    store = storage.SQLiteStore(tmp_path / "history.sqlite")
    reports = []
    with httpx.Client(transport=transport) as client:
        for _ in range(2):
            revisions, rows, notes = collect(
                GitHubClient(client), REPO, [1, 2], store, Redactor(), save=True
            )
            reports.append(compare(REPO, [1, 2], revisions, rows, notes)["findings"])

    assert sum(path.endswith("/logs") for path in requests) == 2
    assert reports[1] == reports[0]
    assert len(reports[0]) == retained
    for finding in reports[0]:
        assert finding["status"] == "shared"
        assert finding["context"] == "matching_observed_configuration"
        assert [item["step_number"] for item in finding["occurrences"]] == [1, 1]


def test_v2_migration_rebases_pruning_and_repository_isolation(tmp_path, monkeypatch):
    store = storage.SQLiteStore(tmp_path / "history.sqlite")
    migrations = storage._MIGRATIONS
    monkeypatch.setattr(storage, "_MIGRATIONS", migrations[:2])
    store.initialize()
    store.save(REPO, [])
    monkeypatch.setattr(storage, "_MIGRATIONS", migrations)
    assert store.status() == 2
    assert store.comparison_rows(REPO, [1, 2], 2) == ([], [], False)
    store.initialize()
    assert store.status() == 3
    for rebase in (False, True):
        transport, _ = mock_github(rebase=rebase)
        with httpx.Client(transport=transport) as client:
            collect(GitHubClient(client), REPO, [1, 2], store, Redactor(), save=True)
    revisions, rows, _ = store.comparison_rows(REPO, [1, 2], 2)
    assert {item.base for item in revisions} == {"b" * 40}
    assert {row.job_id for row in rows} == {201, 202}
    assert all(row.base == "b" * 40 for row in rows)
    with closing(sqlite3.connect(store.path)) as db, db:
        db.execute("INSERT INTO repositories VALUES(2, 99, 'other/shop', 'public')")
        db.execute(
            "INSERT INTO pr_revisions VALUES(99, 2, 1, ?, ?, 1, 0)", ("c" * 40, BASE)
        )
        with pytest.raises(sqlite3.IntegrityError, match="repositories differ"):
            db.execute(
                """INSERT INTO pr_attempts(revision_id, attempt_id, workflow_digest,
                                               provenance, complete)
                SELECT 99, id, NULL, 'github_pr_reference', 0 FROM attempts LIMIT 1"""
            )
    assert (
        store.comparison_rows(Repository(99, "other/shop", "public"), [1, 2], 2)[1]
        == []
    )
    cutoff = 1_800_000_000_000
    assert store.prune(cutoff, dry_run=True)["jobs"] == 2
    store.prune(cutoff, dry_run=False)
    assert not store.comparison_rows(REPO, [1, 2], 2)[1]
    assert all(not item.complete for item in store.comparison_rows(REPO, [1, 2], 2)[0])
    assert store.forget(REPO.slug) == 1
    assert store.comparison_repository(REPO.slug, False) is None


def test_rate_limit_partial_and_opt_in(tmp_path):
    store = storage.SQLiteStore(tmp_path / "history.sqlite")
    transport, _ = mock_github(blocked=202)
    with httpx.Client(transport=transport) as client:
        revisions, rows, notes = collect(
            GitHubClient(client), REPO, [1, 2], store, Redactor(), save=False
        )
    report = compare(REPO, [1, 2], revisions, rows, notes)
    assert not store.path.exists()
    assert report["findings"][0]["status"] == "observed_in_one_pr"
    assert "rate limit" in " ".join(notes).lower()
    assert report["coverage"][1]["failed_job_logs"] == {"unavailable:job": 1}


@pytest.mark.parametrize(
    "options,expected",
    [
        ({"denied": "/pulls/2"}, "unavailable"),
        ({"denied": "/actions/runs/102/attempts/1/jobs"}, "partial"),
        ({"denied": "/commits/" + "f" * 40}, "partial"),
        ({"invalid_fork": True}, "partial"),
        ({"unsupported": True}, "partial"),
    ],
)
def test_unverified_fork_workflow_and_inventory_are_partial(
    tmp_path, options, expected
):
    transport, _ = mock_github(**options)
    store = storage.SQLiteStore(tmp_path / "history.sqlite")
    with httpx.Client(transport=transport) as client:
        revisions, rows, notes = collect(
            GitHubClient(client), REPO, [1, 2], store, Redactor(), save=False
        )
    report = compare(REPO, [1, 2], revisions, rows, notes)
    assert report["coverage"][1]["inventory"] == expected
    assert all(row["status"] == "observed_in_one_pr" for row in report["findings"])


def test_corrupt_cache_does_not_discard_online_reports(tmp_path):
    transport, _ = mock_github()
    store = storage.SQLiteStore(tmp_path / "history.sqlite")
    store.path.write_bytes(b"invalid")
    with httpx.Client(transport=transport) as client:
        revisions, rows, notes = collect(
            GitHubClient(client), REPO, [1, 2], store, Redactor(), save=True
        )
    report = compare(REPO, [1, 2], revisions, rows, notes)
    assert report["findings"][0]["status"] == "shared"
    assert any("History save failed" in note for note in notes)
    assert store.path.read_bytes() == b"invalid"


@pytest.mark.parametrize("fail_count", [0, 1, 2])
@pytest.mark.parametrize("strict", [False, True])
def test_compare_reports_save_failures_without_corrupting_json(
    tmp_path, monkeypatch, fail_count, strict
):
    transport, _ = mock_github()
    client = httpx.Client
    monkeypatch.setattr(
        comparison_cli.httpx, "Client", lambda **_: client(transport=transport)
    )
    monkeypatch.setattr(comparison_cli, "github_token", lambda: TOKEN)
    calls = []

    def save(self, repo, attempts, *, comparison):
        calls.append(comparison[0].number)
        if len(calls) <= fail_count:
            raise HistoryError(f"History database is busy. Retry shortly. {TOKEN}")

    monkeypatch.setattr(storage.SQLiteStore, "save", save)
    options = [
        "compare",
        "--repo",
        REPO.slug,
        "--db",
        str(tmp_path / "history.sqlite"),
        "--pr",
        "1",
        "--pr",
        "2",
        "--format",
        "json",
        "--save-history",
    ]
    if strict:
        options.append("--require-save")
    result = CliRunner().invoke(app, options)
    assert calls == [1, 2]
    assert result.exit_code == int(strict and fail_count > 0)
    report = json.loads(result.stdout)
    assert report["schema_version"] == 1 and report["findings"]
    assert sum("History save failed" in note for note in report["notes"]) == fail_count
    assert result.stderr.count("History save failed") == fail_count
    assert TOKEN not in result.output


def test_empty_discovery_and_old_offline_database(tmp_path, monkeypatch):
    transport, _ = mock_github(denied="/pulls")
    client = httpx.Client
    monkeypatch.setattr(
        comparison_cli.httpx, "Client", lambda **_: client(transport=transport)
    )
    store = storage.SQLiteStore(tmp_path / "history.sqlite")
    runner = CliRunner()
    args = ["compare", "--repo", REPO.slug, "--db", str(store.path), "--discover"]
    denied = runner.invoke(app, [*args, "--anonymous"])
    assert denied.exit_code == 0
    assert "Fewer than two PRs" in denied.stdout and "PR discovery" in denied.stdout
    missing = runner.invoke(app, [*args, "--offline"])
    assert missing.exit_code == 1 and "No saved history" in missing.stderr
    migrations = storage._MIGRATIONS
    monkeypatch.setattr(storage, "_MIGRATIONS", migrations[:2])
    store.save(REPO, [])
    monkeypatch.setattr(storage, "_MIGRATIONS", migrations)
    old = runner.invoke(app, [*args, "--offline"])
    assert old.exit_code == 1 and "history init" in old.stderr


@pytest.mark.parametrize("option", ["request", "deadline", "logs", "observations"])
def test_global_budgets_preserve_bounded_output(tmp_path, monkeypatch, option):
    transport, requests = mock_github()
    store = storage.SQLiteStore(tmp_path / "history.sqlite")
    with httpx.Client(transport=transport) as client:
        api = GitHubClient(client, request_budget=10 if option == "request" else 300)
        if option == "deadline":
            api._limits.deadline = 0
        if option == "logs":
            monkeypatch.setattr(
                comparison_collection,
                "MAX_TOTAL_LOG_BYTES",
                len(LOG) + len(f"\nToken: {TOKEN}\n".encode()),
            )
        if option == "observations":
            monkeypatch.setattr(comparison_collection, "MAX_OBSERVATIONS", 2)
        _, rows, notes = collect(api, REPO, [1, 2], store, Redactor(), save=False)
    if option == "request":
        assert len(requests) == 10 and any("request budget" in note for note in notes)
    elif option == "deadline":
        assert not requests and any("time limit" in note for note in notes)
    elif option == "logs":
        assert sum(path.endswith("/logs") for path in requests) == 1
        assert any(row.log_status == "budget_exhausted" for row in rows)
    else:
        assert len(rows) == 2 and any("Observation limit" in note for note in notes)


def test_private_consent_and_cli_validation(tmp_path, monkeypatch):
    transport, requests = mock_github(private=True)
    monkeypatch.setattr(comparison_cli, "github_token", lambda: None)
    client = httpx.Client
    monkeypatch.setattr(
        comparison_cli.httpx, "Client", lambda **_: client(transport=transport)
    )
    path = tmp_path / "history.sqlite"
    runner = CliRunner()
    args = ["compare", "--repo", REPO.slug, "--db", str(path), "--pr", "1", "--pr", "2"]
    rejected = runner.invoke(app, [*args, "--save-history"])
    assert rejected.exit_code == 1 and "--allow-private-history" in rejected.stderr
    assert requests == [""] and not path.exists()
    accepted = runner.invoke(app, [*args, "--allow-private-history", "--save-history"])
    assert accepted.exit_code == 0, accepted.output
    assert runner.invoke(app, [*args, "--offline"]).exit_code == 1
    assert (
        runner.invoke(app, [*args, "--offline", "--allow-private-history"]).exit_code
        == 0
    )
    for extra in (
        ["--discover"],
        ["--limit", "3"],
        ["--format", "html"],
        ["--offline", "--save-history"],
        ["--require-save"],
        ["--since", "2027-01-01", "--until", "2026-01-01"],
    ):
        assert runner.invoke(app, [*args, *extra]).exit_code == 2
    invalid = runner.invoke(
        app, ["compare", "--repo", "example/x?token=no", "--discover"]
    )
    assert invalid.exit_code == 1 and "token=no" not in invalid.output
    assert not invalid.stdout and "--repo OWNER/REPO" in invalid.stderr


def test_workflow_callee_cycle_and_external_reference():
    from failmatrix.github import WorkflowFile
    from failmatrix.workflows import workflow_chain

    files = {
        "caller": WorkflowFile(
            "a", "jobs: {run: {uses: ./.github/workflows/child.yml}}"
        ),
        ".github/workflows/child.yml": WorkflowFile("b", "jobs: {test: {steps: []}}"),
    }
    assert workflow_chain("caller", files.__getitem__) == (
        (".github/workflows/child.yml", "b"),
        ("caller", "a"),
    )
    files[".github/workflows/child.yml"] = files["caller"]
    with pytest.raises(ValueError, match="cycle"):
        workflow_chain("caller", files.__getitem__)
    with pytest.raises(ValueError, match="file limit"):
        workflow_chain("caller", files.__getitem__, limit=1)
    files[".github/workflows/child.yml"] = WorkflowFile(
        "c", "jobs: {test: {uses: foo/bar@v1}}"
    )
    with pytest.raises(ValueError, match="non-local"):
        workflow_chain("caller", files.__getitem__)
