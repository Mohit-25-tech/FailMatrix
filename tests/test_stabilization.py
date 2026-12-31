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

import httpx
import pytest
from typer.testing import CliRunner

from failmatrix.classification import classify_log
from failmatrix.cli import app
from failmatrix.github import GitHubClient, GitHubError, parse_target
from failmatrix.grouping import group_failures

TARGET = parse_target("https://github.com/org/repo/actions/runs/10")
SHA = "a" * 40


def test_timed_pytest_summary_binds_dotted_section_and_normalizes_venv():
    node = "test/sub/test_suite.py::TestSuite::test_case"
    log = (
        "_ TestSuite.test_case _\n"
        "Traceback (most recent call last):\n"
        '  File "/opt/py311/lib/python3.11/site-packages/lib/mod.py", line 8, in go\n'
        "AttributeError: object has no attribute 'mock_field'\n"
        "FAILED [0.012s] sub/test_suite.py::TestSuite::test_case - "
        "AttributeError: object has no attribute 'mock_field'\n"
        f"FAILED CONSISTENTLY: {node}\n"
        f"The following tests failed consistently: ['{node}']\n"
    )
    first = classify_log(log, "downloaded", "Run tests")
    other = classify_log(
        log.replace("311", "314").replace("3.11", "3.14"), "downloaded"
    )
    distinct = classify_log(log.replace("mock_field", "other_field"), "downloaded")
    assert first.primary_test_id == node
    assert first.exception_type == "AttributeError"
    assert first.stack_trace[-1].endswith("in go")
    assert first.failed_step is None
    assert first.fingerprint == other.fingerprint != distinct.fingerprint


def test_pytest_bare_assertion_gets_source_expression_location_and_full_node():
    log = (
        "_________ test_format[case_a] _________\n"
        ">       assert result == 'expected value'\n"
        "E       AssertionError\n\n"
        "pkg\\tests\\test_text.py:232: AssertionError\n"
        "FAILED pkg/tests/test_text.py::test_format[case_a] - AssertionError\n"
    )
    result = classify_log(log, "downloaded")
    assert result.primary_test_id == "pkg/tests/test_text.py::test_format[case_a]"
    assert result.message == "AssertionError: assert result == 'expected value'"
    assert result.stack_trace == ('File "pkg\\tests\\test_text.py", line 232',)
    assert result.exception_type == "AssertionError"


def test_policy_and_benchmark_diagnostics_win_over_nonfatal_resolver_notice():
    notice = "ERROR: pip's dependency resolver does not currently take into account\n"
    policy = "##[error]PR title must start with a component name"
    performance = "##[error]Performance regression detected in parse_csv: 12% > 5%"
    assert classify_log(notice + policy, "downloaded").category == "repository_policy"
    assert classify_log(notice + performance, "downloaded").category == "performance"
    assert (
        classify_log(
            notice + "No performance regression detected", "downloaded"
        ).category
        is None
    )


def test_version_flag_matches_version_command():
    runner = CliRunner()
    flag, command = runner.invoke(app, ["--version"]), runner.invoke(app, ["version"])
    assert flag.exit_code == command.exit_code == 0
    assert flag.stdout == command.stdout


def run_metadata(**overrides):
    return {
        "id": 10,
        "head_sha": SHA,
        "event": "pull_request",
        "run_attempt": 1,
        "status": "completed",
        "conclusion": "failure",
        **overrides,
    }


def test_transient_http_retries_and_keeps_first_page_when_second_page_fails(
    monkeypatch,
):
    monkeypatch.setattr("failmatrix.github.time.sleep", lambda _: None)
    attempts = []

    def route(request):
        path = request.url.path
        if path.endswith("/runs/10"):
            return httpx.Response(200, json=run_metadata())
        if path.endswith("/jobs") and request.url.params.get("page") == "2":
            attempts.append(request.url)
            return httpx.Response(503)
        if path.endswith("/jobs"):
            return httpx.Response(
                200,
                json={
                    "jobs": [
                        {"id": 100, "status": "completed", "conclusion": "success"}
                    ]
                },
                headers={"Link": '<?page=2>; rel="next"'},
            )
        raise AssertionError(path)

    with httpx.Client(transport=httpx.MockTransport(route)) as http:
        result = GitHubClient(http).collect(TARGET)
    assert len(attempts) == 3
    assert result.runs[0].attempts[0].jobs[0].metadata["id"] == 100
    assert "HTTP 503" in result.notes[0]


def test_large_job_uses_one_failed_step_without_reading_oversized_body(monkeypatch):
    monkeypatch.setattr("failmatrix.github.MAX_LOG_BYTES", 100)

    class Unread(httpx.SyncByteStream):
        def __iter__(self):
            raise AssertionError("oversize whole-job body must be left unread")

    def route(request):
        path = request.url.path
        if path.endswith("/runs/10"):
            return httpx.Response(200, json=run_metadata())
        if path.endswith("/attempts/1/jobs"):
            return httpx.Response(
                200,
                json={
                    "jobs": [
                        {
                            "id": 100,
                            "status": "completed",
                            "conclusion": "failure",
                            "steps": [
                                {"number": 2, "name": "Tests", "conclusion": "failure"}
                            ],
                        }
                    ]
                },
            )
        if path.endswith("/steps/2/logs"):
            assert request.headers["x-github-api-version"] == "2026-03-10"
            return httpx.Response(
                200, text="FAILED test_file.py::test_item - AssertionError: bad\n"
            )
        assert path.endswith("/jobs/100/logs")
        return httpx.Response(200, headers={"Content-Length": "1000"}, stream=Unread())

    with httpx.Client(transport=httpx.MockTransport(route)) as http:
        result = GitHubClient(http).collect(TARGET)
    job = result.runs[0].attempts[0].jobs[0]
    assert job.log_scope == "failed_step"
    grouping, classifications = group_failures(result)
    assert classifications[(10, 1, 100)].failed_step == "Tests"
    assert grouping.revision is None and grouping.unique_failure_count == 1


def test_chunked_overflow_job_log_falls_back_to_failed_step(monkeypatch):
    monkeypatch.setattr("failmatrix.github.MAX_LOG_BYTES", 80)

    class ChunkedOverflow(httpx.SyncByteStream):
        def __iter__(self):
            yield b"setup output line 1\n" * 4
            yield b"more setup output\n"

    def route(request):
        path = request.url.path
        if path.endswith("/runs/10"):
            return httpx.Response(200, json=run_metadata())
        if path.endswith("/attempts/1/jobs"):
            return httpx.Response(
                200,
                json={
                    "jobs": [
                        {
                            "id": 100,
                            "status": "completed",
                            "conclusion": "failure",
                            "steps": [
                                {"number": 2, "name": "Tests", "conclusion": "failure"}
                            ],
                        }
                    ]
                },
            )
        if path.endswith("/steps/2/logs"):
            assert request.headers["x-github-api-version"] == "2026-03-10"
            return httpx.Response(
                200, text="FAILED test_file.py::test_item - AssertionError: bad\n"
            )
        assert path.endswith("/jobs/100/logs")
        return httpx.Response(200, stream=ChunkedOverflow())

    with httpx.Client(transport=httpx.MockTransport(route)) as http:
        result = GitHubClient(http).collect(TARGET)
    job = result.runs[0].attempts[0].jobs[0]
    assert job.log_scope == "failed_step"
    assert job.log_status == "downloaded"
    grouping, classifications = group_failures(result)
    assert classifications[(10, 1, 100)].failed_step == "Tests"
    assert grouping.revision is None and grouping.unique_failure_count == 1


def test_action_required_attempt_without_jobs_is_not_reported_as_a_pass():
    def route(request):
        if request.url.path.endswith("/runs/10"):
            return httpx.Response(200, json=run_metadata(conclusion="action_required"))
        return httpx.Response(200, json={"jobs": []})

    with httpx.Client(transport=httpx.MockTransport(route)) as http:
        result = GitHubClient(http).collect(TARGET)
    assert result.runs[0].attempts[0].jobs == []
    assert any("action_required and listed no jobs" in note for note in result.notes)


def test_baseline_candidates_are_read_from_second_page():
    def route(request):
        page = request.url.params.get("page")
        metadata = run_metadata(id=20 if page else 10, event="push", head_branch="main")
        return httpx.Response(
            200,
            json={"workflow_runs": [metadata], "total_count": 12},
            headers={} if page else {"Link": '<?page=2>; rel="next"'},
        )

    with httpx.Client(transport=httpx.MockTransport(route)) as http:
        runs = GitHubClient(http).baseline_runs("org/repo", "main", SHA)
    assert [run.metadata["id"] for run in runs] == [10, 20]


@pytest.mark.parametrize("status", [403, 429])
def test_rate_limited_api_stops_log_and_baseline_requests(status):
    requested = []

    def route(request):
        path = request.url.path
        requested.append(path)
        if path.endswith("/runs/10"):
            return httpx.Response(200, json=run_metadata())
        if path.endswith("/jobs"):
            jobs = [
                {"id": number, "status": "completed", "conclusion": "failure"}
                for number in (20, 21)
            ]
            return httpx.Response(200, json={"jobs": jobs})
        return httpx.Response(status, headers={"Retry-After": "8"})

    with httpx.Client(transport=httpx.MockTransport(route)) as http:
        client = GitHubClient(http)
        evidence = client.collect(TARGET)
        with pytest.raises(GitHubError, match="rate limit"):
            client.baseline_reader().baseline_runs("org/repo", "main", SHA)
    assert len(requested) == 3
    assert requested[-1].endswith("/jobs/20/logs")
    assert [job.log_status for job in evidence.runs[0].attempts[0].jobs] == [
        "unavailable",
        "unavailable",
    ]


def test_collection_time_limit_preserves_metadata_and_stops_baseline(monkeypatch):
    now = 0.0
    paths = []
    monkeypatch.setattr("failmatrix.github.COLLECTION_SECONDS", 5)
    monkeypatch.setattr("failmatrix.github.time.monotonic", lambda: now)

    def route(request):
        nonlocal now
        assert request.extensions["timeout"]["read"] <= 5
        paths.append(request.url.path)
        if request.url.path.endswith("/runs/10"):
            return httpx.Response(200, json=run_metadata())
        now = 5.0
        return httpx.Response(
            200,
            json={"jobs": [{"id": 20, "status": "completed", "conclusion": "failure"}]},
        )

    with httpx.Client(transport=httpx.MockTransport(route)) as http:
        client = GitHubClient(http)
        evidence = client.collect(TARGET)
        with pytest.raises(GitHubError, match="collection time limit"):
            client.baseline_reader().baseline_runs("org/repo", "main", SHA)
    assert len(paths) == 2
    assert evidence.runs[0].attempts[0].jobs[0].log_status == "unavailable"
    assert "collection time limit" in evidence.notes[0]


def test_transient_failure_loading_optional_pr_does_not_drop_the_run(monkeypatch):
    monkeypatch.setattr("failmatrix.github.time.sleep", lambda _: None)

    def route(request):
        if request.url.path.endswith("/runs/10"):
            return httpx.Response(200, json=run_metadata(pull_requests=[{"number": 8}]))
        if request.url.path.endswith("/pulls/8"):
            return httpx.Response(503)
        return httpx.Response(200, json={"jobs": []})

    with httpx.Client(transport=httpx.MockTransport(route)) as http:
        evidence = GitHubClient(http).collect(TARGET)
    assert evidence.runs[0].metadata["id"] == 10
    assert evidence.pull_request is None
    assert evidence.notes[0] == "Associated PR: GitHub returned HTTP 503."
