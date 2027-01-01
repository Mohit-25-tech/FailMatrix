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

from contextlib import contextmanager
from urllib.parse import parse_qs

import httpx
import pytest

from failmatrix import github
from failmatrix.github import GitHubClient, GitHubError, Target, parse_target

ROOT = "/repos/org/repo"


def run(status="completed", attempts=1, **overrides):
    return {
        "id": 10,
        "run_attempt": attempts,
        "status": status,
        "head_sha": "head",
        "event": "pull_request",
        **overrides,
    }


def job(job_id=20, conclusion="failure", status="completed"):
    return {"id": job_id, "status": status, "conclusion": conclusion}


def response(payload, **kwargs):
    return httpx.Response(200, json=payload, **kwargs)


def collect(handler, route="actions/runs/10", token=None):
    def checked(request):
        assert request.method == "GET"
        if request.url.host == "api.github.com" and request.url.path != "/final":
            assert request.headers["user-agent"] == "FailMatrix"
        return handler(request)

    with httpx.Client(transport=httpx.MockTransport(checked)) as client:
        return GitHubClient(client, token).collect(
            parse_target(f"https://github.com/org/repo/{route}")
        )


@pytest.mark.parametrize(
    ("url", "target"),
    [
        (
            "https://github.com/org/repo/pull/12?tab=checks#x",
            Target("org/repo", "pr", 12),
        ),
        ("https://github.com/org/repo/actions/runs/10/", Target("org/repo", "run", 10)),
        (
            "https://github.com/org/repo/actions/runs/10/attempts/2",
            Target("org/repo", "run", 10, 2),
        ),
    ],
)
def test_valid_target(url, target):
    assert parse_target(url) == target


@pytest.mark.parametrize(
    "url",
    [
        "http://github.com/org/repo/pull/1",
        "https://github.com.example.org/org/repo/pull/1",
        "https://token@github.com/org/repo/pull/1",
        "https://github.com:443/org/repo/pull/1",
        "https://github.com/org/../pull/1",
        "https://github.com/org/repo/pull/1/attempts/2",
        "https://github.com/org/repo/pull/0",
        "https://github.com/org/repo/issues/1",
        "https://github.com/org/repo%2fother/pull/1",
    ],
)
def test_rejects_invalid_target_without_echoing_it(url):
    with pytest.raises(GitHubError) as error:
        parse_target(url)
    assert url not in str(error.value)


@pytest.mark.parametrize(
    ("options", "expected_state"),
    [({}, "all"), ({"state": "open"}, "open"), ({"state": "closed"}, "closed")],
)
def test_pull_requests_filters_by_state(options, expected_state):
    def handler(request):
        assert request.method == "GET" and request.url.path == f"{ROOT}/pulls"
        assert dict(request.url.params) == {
            "state": expected_state,
            "sort": "updated",
            "direction": "desc",
            "per_page": "2",
        }
        return response([{"number": 2}, {"number": 1}])

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert GitHubClient(client).pull_requests("org/repo", 2, **options) == [2, 1]


def test_pull_requests_rejects_invalid_state_before_request():
    def unexpected_request(request):
        pytest.fail("Invalid state should fail before sending a request")

    with httpx.Client(transport=httpx.MockTransport(unexpected_request)) as client:
        with pytest.raises(GitHubError, match="state"):
            GitHubClient(client).pull_requests("org/repo", 2, state="merged")


def test_fork_pr_discovers_current_head_and_merge_runs_across_pages():
    pr = {
        "number": 12,
        "head": {"sha": "head", "repo": {"id": 42}},
        "base": {"sha": "base"},
        "merge_commit_sha": "merge",
    }

    def handler(request):
        path = request.url.path
        if path.endswith("/pulls/12"):
            return response(pr)
        if path.endswith("/attempts/1/jobs"):
            return response({"jobs": []})
        query = parse_qs(request.url.query.decode())
        assert path == f"{ROOT}/actions/runs"
        if query.get("page") == ["2"]:
            return response({"workflow_runs": [run()]})
        if query["head_sha"] == ["head"]:
            return response(
                {
                    "workflow_runs": [
                        run(id=11, pull_requests=[{"number": 99}]),
                        run(id=12, head_repository={"id": 99}),
                        run(id=13, event="push"),
                    ]
                },
                headers={"Link": f'<https://api.github.com{path}?page=2>; rel="next"'},
            )
        assert query["head_sha"] == ["merge"]
        return response({"workflow_runs": [run(), run(id=14, head_sha="merge")]})

    evidence = collect(handler, "pull/12")
    assert evidence.pull_request == pr
    assert [item.metadata["id"] for item in evidence.runs] == [10, 14]
    assert evidence.notes == []


def test_attempts_paginate_jobs_and_collect_only_completed_failures():
    paths = []

    def handler(request):
        path = request.url.path
        paths.append(path)
        if path.endswith("/runs/10"):
            return response(run("in_progress", 2))
        if path.endswith("/attempts/1"):
            return response(run(attempts=1))
        if path.endswith("/attempts/1/jobs"):
            if request.url.params.get("page") == "2":
                return response({"jobs": [job(21, "success")]})
            return response(
                {"jobs": [job()]},
                headers={"Link": '<?page=2>; rel="next"'},
            )
        if path.endswith("/attempts/2/jobs"):
            return response({"jobs": [job(22, None, "in_progress")]})
        assert path.endswith("/jobs/20/logs")
        return httpx.Response(200, content=b"failed")

    evidence = collect(handler)
    first, second = evidence.runs[0].attempts
    assert first.jobs[0].log == "failed"
    assert first.jobs[1].log_status == second.jobs[0].log_status == "not_requested"
    assert paths.count(f"{ROOT}/actions/runs/10/attempts/1/jobs") == 2
    assert "incomplete" in evidence.notes[0]


@pytest.mark.parametrize("limit", ["request budget", "collection time limit"])
def test_shared_limit_stops_scheduling_attempts_and_preserves_results(
    monkeypatch, limit
):
    now = 0.0
    scheduled = []
    monkeypatch.setattr(github, "COLLECTION_SECONDS", 5)
    monkeypatch.setattr(github.time, "monotonic", lambda: now)

    def handler(request):
        nonlocal now
        path = request.url.path
        if path.endswith("/runs/10"):
            return response(run(attempts=5))
        if path.endswith("/attempts/1"):
            return response(run())
        assert path.endswith("/attempts/1/jobs")
        if limit == "collection time limit":
            now = 5.0
        return response({"jobs": [job(20, "success")]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        client = GitHubClient(
            http, request_budget=3 if limit == "request budget" else None
        )
        send = client._send

        def record(url, headers):
            scheduled.append(url.path.removeprefix(f"{ROOT}/actions/runs/10"))
            return send(url, headers)

        monkeypatch.setattr(client, "_send", record)
        evidence = client.collect(Target("org/repo", "run", 10))

    # Count calls to the adapter as well as the requests that reach the transport:
    # the transport was already quiet after exhaustion.
    assert scheduled == ["", "/attempts/1", "/attempts/1/jobs"]
    assert [attempt.number for attempt in evidence.runs[0].attempts] == [1]
    assert evidence.runs[0].attempts[0].jobs[0].metadata["id"] == 20
    assert len(evidence.notes) == 1
    assert limit in evidence.notes[0] and "omitted" in evidence.notes[0]


def test_exhaustion_between_job_pages_keeps_the_jobs_already_listed():
    def handler(request):
        path = request.url.path
        if path.endswith("/runs/10"):
            return response(run(attempts=3))
        if path.endswith("/attempts/1"):
            return response(run())
        assert path.endswith("/attempts/1/jobs") and "page" not in request.url.params
        return response(
            {"jobs": [job(20), job(21, "success")]},
            headers={"Link": '<?page=2>; rel="next"'},
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        evidence = GitHubClient(http, request_budget=3).collect(
            Target("org/repo", "run", 10)
        )
    (attempt,) = evidence.runs[0].attempts
    assert [(j.metadata["id"], j.log_status) for j in attempt.jobs] == [
        (20, "unavailable"),
        (21, "not_requested"),
    ]
    assert len(evidence.notes) == 1 and "request budget" in evidence.notes[0]


def test_a_stopped_pr_collection_still_returns_known_run_metadata():
    pr = {"number": 12, "head": {"sha": "head"}, "base": {"sha": "base"}}

    def handler(request):
        if request.url.path.endswith("/pulls/12"):
            return response(pr)
        assert request.url.path == f"{ROOT}/actions/runs"
        return response({"workflow_runs": [run(id=10), run(id=11)]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        evidence = GitHubClient(http, request_budget=2).collect(
            Target("org/repo", "pr", 12)
        )
    assert evidence.pull_request == pr
    assert [(r.metadata["id"], r.attempts) for r in evidence.runs] == [
        (10, []),
        (11, []),
    ]
    assert len(evidence.notes) == 1 and "request budget" in evidence.notes[0]


def test_a_missing_attempt_does_not_stop_other_attempts():
    def handler(request):
        path = request.url.path
        if path.endswith("/runs/10"):
            return response(run(attempts=3))
        if path.endswith("/attempts/1"):
            return httpx.Response(404)
        if path.endswith("/attempts/2"):
            return response(run(attempts=2))
        assert path.endswith(("/attempts/2/jobs", "/attempts/3/jobs"))
        return response({"jobs": [job(20, "success")]})

    evidence = collect(handler)
    assert [attempt.number for attempt in evidence.runs[0].attempts] == [2, 3]
    assert len(evidence.notes) == 1
    assert "attempt 1" in evidence.notes[0] and "HTTP 404" in evidence.notes[0]


def test_direct_attempt_collects_linked_pr_and_only_selected_attempt():
    pr = {"number": 12, "head": {"sha": "head"}, "base": {"sha": "base"}}
    responses = {
        f"{ROOT}/actions/runs/10": run(attempts=2, pull_requests=[{"number": 12}]),
        f"{ROOT}/pulls/12": pr,
        f"{ROOT}/actions/runs/10/attempts/2/jobs": {"jobs": []},
    }
    evidence = collect(
        lambda r: response(responses[r.url.path]), "actions/runs/10/attempts/2"
    )
    assert evidence.pull_request == pr
    assert [a.number for a in evidence.runs[0].attempts] == [2]


@pytest.mark.parametrize("attempts", [0, -1, True, False, "2", None, 1.5])
def test_collect_rejects_invalid_run_attempt(attempts):
    def handler(request):
        assert request.url.path.endswith("/runs/10")
        return response(run(attempts=attempts))

    with pytest.raises(GitHubError, match="unexpected evidence metadata"):
        collect(handler)


@pytest.mark.parametrize(
    ("ending", "status", "text"),
    [
        ("eof", "downloaded", "ok\nxy"),
        ("overflow", "truncated", "ok\n"),
        ("interrupted", "interrupted", "ok\n"),
        ("late_eof", "timed_out", "ok\n"),
    ],
)
def test_chunked_log_at_byte_limit(monkeypatch, ending, status, text):
    now = 0.0
    monkeypatch.setattr(github.time, "monotonic", lambda: now)

    class Stream(httpx.SyncByteStream):
        def __iter__(self):
            nonlocal now
            yield b"ok\n"
            yield b"xy"
            if ending == "overflow":
                yield b"z\n"
                pytest.fail("reading must stop at the first evidence of overflow")
            if ending == "interrupted":
                raise httpx.ReadError("stream interrupted")
            if ending == "late_eof":
                now += 31

    def handler(request):
        return httpx.Response(200, stream=Stream())

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        reader = GitHubClient(client)
        raw, actual, downloaded = reader.baseline_log(
            "org/repo", github.Job({"id": 20}), 5, []
        )
        assert downloaded == 5
        assert raw == b"ok\nxy"
        assert actual == status
        assert reader.log_text(raw, actual) == text


@pytest.mark.parametrize(("size", "status"), [("5", "downloaded"), ("6", "truncated")])
def test_declared_log_size_needs_no_lookahead(size, status):
    class Stream(httpx.SyncByteStream):
        def __iter__(self):
            yield b"abcde"
            pytest.fail("the advertised size already resolves the boundary")

    def handler(request):
        return httpx.Response(200, headers={"Content-Length": size}, stream=Stream())

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        reader = GitHubClient(client)
        result = reader.baseline_log("org/repo", github.Job({"id": 20}), 5, [])
        assert result == (b"abcde", status, 5)


def test_redirect_strips_credentials_and_enforces_log_budgets(monkeypatch):
    monkeypatch.setattr(github, "MAX_LOG_BYTES", 5)
    monkeypatch.setattr(github, "MAX_TOTAL_LOG_BYTES", 8)

    class Stream(httpx.SyncByteStream):
        def __iter__(self):
            yield b"abc"
            yield b"def"
            pytest.fail("ingestion must stop reading once the byte limit is reached")

    def handler(request):
        if request.url.host == "log.blob.core.windows.net":
            assert "authorization" not in request.headers
            assert "cookie" not in request.headers
            return httpx.Response(200, stream=Stream())
        assert request.headers["authorization"] == "Bearer local-token"
        if request.url.path.endswith("/runs/10"):
            return response(run())
        if request.url.path.endswith("/attempts/1/jobs"):
            return response({"jobs": [job(), job(21), job(22)]})
        assert request.url.path.endswith(("/jobs/20/logs", "/jobs/21/logs"))
        return httpx.Response(
            302,
            headers={"Location": "https://log.blob.core.windows.net/path?sig=private"},
        )

    jobs = collect(handler, token="local-token").runs[0].attempts[0].jobs
    assert [(j.log_status, j.log) for j in jobs] == [
        ("truncated", ""),
        ("truncated", ""),
        ("budget_exhausted", None),
    ]


@pytest.mark.parametrize(
    "location", ["https://evil.test/secret", "http://api.github.com/private"]
)
def test_rejects_untrusted_metadata_redirects(location):
    def handler(request):
        assert request.url.host == "api.github.com"
        return httpx.Response(302, headers={"Location": location})

    with pytest.raises(GitHubError, match="untrusted") as error:
        collect(handler, token="local-token")
    assert location not in str(error.value)


@pytest.mark.parametrize(
    ("failure", "step_bytes"),
    [
        ("empty", 0),
        ("unsupported_encoding", 0),
        ("unsupported_content", 3),
        ("timed_out", 3),
        ("interrupted", 3),
        ("truncated", 10),
        ("expired", 0),
    ],
)
def test_preflight_retries_job_with_remaining_bytes(monkeypatch, failure, step_bytes):
    monkeypatch.setattr(github, "MAX_LOG_BYTES", 10)
    now = 0.0
    monkeypatch.setattr(github.time, "monotonic", lambda: now)
    paths = []
    job_path = f"{ROOT}/actions/jobs/20"
    body = b"x\nmore job output"

    class StepStream(httpx.SyncByteStream):
        def __iter__(self):
            nonlocal now
            if failure == "timed_out":
                now += 31
                yield b"xx\n"
            elif failure == "interrupted":
                yield b"xx\n"
                raise httpx.ReadError("interrupted")
            elif failure == "unsupported_content":
                yield b"x\0x"
            elif failure == "truncated":
                yield b"x" * 11

    def handler(request):
        paths.append(request.url.path)
        if request.url.path == f"{job_path}/logs":
            return httpx.Response(200, content=body)
        assert request.url.path == f"{job_path}/steps/2/logs"
        if failure == "expired":
            return httpx.Response(410)
        if failure == "unsupported_encoding":
            return httpx.Response(200, headers={"Content-Encoding": "gzip"})
        return httpx.Response(200, stream=StepStream())

    item = github.Job({**job(), "steps": [{"number": 2, "conclusion": "failure"}]})
    notes = []
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        raw, status, downloaded = GitHubClient(client)._job_log(ROOT, item, 12, notes)
    assert paths == [f"{job_path}/logs", f"{job_path}/steps/2/logs", f"{job_path}/logs"]
    assert item.log_scope == "job"
    assert status == "truncated"
    assert raw == body[: min(10, 12 - step_bytes)]
    assert downloaded == step_bytes + len(raw)
    if failure in {"timed_out", "interrupted"}:
        assert failure.replace("_", " ") in notes[0]


@pytest.mark.parametrize(
    ("step_code", "expected_note"),
    [(422, "HTTP 422"), (503, "HTTP 503"), (429, "rate limit")],
)
def test_preflight_recoverable_step_error_retries_bounded_job_log(
    monkeypatch, step_code, expected_note
):
    monkeypatch.setattr(github, "MAX_LOG_BYTES", 10)
    monkeypatch.setattr(github.time, "sleep", lambda _: None)
    job_path = f"{ROOT}/actions/jobs/20"
    job_requests = 0
    step_requests = 0
    storage_requests = 0
    body = b"first line\nsecond line\n"

    def handler(request):
        nonlocal job_requests, step_requests, storage_requests
        if request.url.host == "log.blob.core.windows.net":
            storage_requests += 1
            assert "authorization" not in request.headers
            return httpx.Response(429, text="private response body")
        if request.url.path == f"{job_path}/logs":
            job_requests += 1
            return httpx.Response(200, content=body)
        assert request.url.path == f"{job_path}/steps/2/logs"
        step_requests += 1
        if step_code == 429:
            return httpx.Response(
                302,
                headers={"Location": "https://log.blob.core.windows.net/step-log"},
            )
        return httpx.Response(step_code, text="private response body")

    item = github.Job({**job(), "steps": [{"number": 2, "conclusion": "failure"}]})
    notes = []
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        raw, status, downloaded = GitHubClient(client, "local-token")._job_log(
            ROOT, item, 8, notes
        )
    assert (raw, status, downloaded) == (body[:8], "truncated", 8)
    assert item.log_scope == "job"
    assert job_requests == 2
    assert step_requests == (3 if step_code == 503 else 1)
    assert storage_requests == (1 if step_code == 429 else 0)
    assert len(notes) == 1
    assert "Job 20 failed-step log:" in notes[0]
    assert expected_note in notes[0]
    assert "private response body" not in notes[0]
    assert "local-token" not in notes[0]


@pytest.mark.parametrize(
    ("step_code", "headers", "expected_error"),
    [
        (401, {}, "rejected authentication"),
        (429, {}, "rate limit"),
        (403, {"X-RateLimit-Remaining": "0"}, "rate limit"),
    ],
)
def test_preflight_fatal_step_error_does_not_retry_job_log(
    monkeypatch, step_code, headers, expected_error
):
    monkeypatch.setattr(github, "MAX_LOG_BYTES", 5)
    paths = []
    job_path = f"{ROOT}/actions/jobs/20"

    def handler(request):
        paths.append(request.url.path)
        if request.url.path == f"{job_path}/logs":
            return httpx.Response(200, content=b"oversized")
        assert request.url.path == f"{job_path}/steps/2/logs"
        return httpx.Response(step_code, headers=headers)

    item = github.Job({**job(), "steps": [{"number": 2, "conclusion": "failure"}]})
    notes = []
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(GitHubError, match=expected_error) as error:
            GitHubClient(client, "local-token")._job_log(ROOT, item, 5, notes)
    assert paths == [f"{job_path}/logs", f"{job_path}/steps/2/logs"]
    assert error.value.downloaded_log_bytes == 0
    assert notes == []


@pytest.mark.parametrize(
    ("step_body", "first_status", "scope", "next_status"),
    [
        (b"bad\0", "unavailable", "job", "truncated"),
        (b"1234567", "budget_exhausted", "job", "budget_exhausted"),
        (b"ok\nmore", "truncated", "failed_step", "budget_exhausted"),
    ],
)
def test_preflight_preserves_total_budget_for_subsequent_jobs(
    monkeypatch, step_body, first_status, scope, next_status
):
    monkeypatch.setattr(github, "MAX_TOTAL_LOG_BYTES", 6)
    job_requests = 0

    def handler(request):
        nonlocal job_requests
        path = request.url.path
        if path.endswith("/runs/10"):
            return response(run())
        if path.endswith("/jobs"):
            step = {"number": 2, "conclusion": "failure"}
            return response({"jobs": [{**job(), "steps": [step]}, job(21)]})
        if path.endswith("/jobs/20/logs"):
            job_requests += 1
            if job_requests == 1:
                return httpx.Response(200, content=b"oversized")
            return httpx.Response(410)
        if path.endswith("/steps/2/logs"):
            return httpx.Response(200, content=step_body)
        assert path.endswith("/jobs/21/logs")
        return httpx.Response(200, content=b"a\nb\n")

    first, second = collect(handler).runs[0].attempts[0].jobs
    assert (first.log_status, first.log_scope) == (first_status, scope)
    assert second.log_status == next_status
    if first_status == "unavailable":
        assert job_requests == 2
        assert second.log == "a\n"
    else:
        assert job_requests == 1


def test_chunked_overflow_tries_failed_step_fallback_with_credential_isolation(
    monkeypatch,
):
    monkeypatch.setattr(github, "MAX_LOG_BYTES", 20)
    requested: list[str] = []

    class OverflowStream(httpx.SyncByteStream):
        def __iter__(self):
            yield b"whole job line\n12345"
            yield b"overflow\n"
            pytest.fail("whole-job stream must stop reading after confirming overflow")

    def handler(request):
        requested.append(request.url.path)
        if request.url.host == "log.blob.core.windows.net":
            assert "authorization" not in request.headers
            assert "cookie" not in request.headers
            if "step-log" in request.url.path:
                return httpx.Response(200, text="step ok\npartial-tail")
            return httpx.Response(200, stream=OverflowStream())
        assert request.headers["authorization"] == "Bearer local-token"
        if request.url.path.endswith("/runs/10"):
            return response(run())
        if request.url.path.endswith("/attempts/1/jobs"):
            return response(
                {
                    "jobs": [
                        {
                            **job(),
                            "steps": [
                                {"number": 2, "name": "Tests", "conclusion": "failure"}
                            ],
                        }
                    ]
                }
            )
        if request.url.path.endswith("/jobs/20/logs"):
            return httpx.Response(
                302,
                headers={"Location": "https://log.blob.core.windows.net/job-log"},
            )
        assert request.url.path.endswith("/jobs/20/steps/2/logs")
        assert request.headers["x-github-api-version"] == "2026-03-10"
        return httpx.Response(
            302,
            headers={"Location": "https://log.blob.core.windows.net/step-log"},
        )

    item = collect(handler, token="local-token").runs[0].attempts[0].jobs[0]
    assert item.log_scope == "failed_step"
    assert item.log_status == "downloaded"
    assert item.log == "step ok\npartial-tail"
    assert requested.count("/repos/org/repo/actions/jobs/20/logs") == 1
    assert requested.count("/repos/org/repo/actions/jobs/20/steps/2/logs") == 1


@pytest.mark.parametrize("step_code", [404, 405, 422, 503])
def test_chunked_overflow_retains_capped_job_log_when_step_unavailable(
    monkeypatch, step_code
):
    monkeypatch.setattr(github, "MAX_LOG_BYTES", 20)
    monkeypatch.setattr(github.time, "sleep", lambda _: None)
    requested: list[str] = []

    class OverflowStream(httpx.SyncByteStream):
        def __iter__(self):
            yield b"complete line\npartia"
            yield b"l tail\n"

    def handler(request):
        requested.append(request.url.path)
        if request.url.path.endswith("/runs/10"):
            return response(run())
        if request.url.path.endswith("/attempts/1/jobs"):
            return response(
                {
                    "jobs": [
                        {
                            **job(),
                            "steps": [
                                {"number": 2, "name": "Tests", "conclusion": "failure"}
                            ],
                        }
                    ]
                }
            )
        if request.url.path.endswith("/jobs/20/logs"):
            return httpx.Response(200, stream=OverflowStream())
        assert request.url.path.endswith("/jobs/20/steps/2/logs")
        return httpx.Response(step_code)

    evidence = collect(handler, token="local-token")
    item = evidence.runs[0].attempts[0].jobs[0]
    assert item.log_scope == "job"
    assert item.log_status == "truncated"
    assert item.log == "complete line\n"
    assert requested.count("/repos/org/repo/actions/jobs/20/logs") == 1
    if step_code == 503:
        assert any(
            "failed-step log" in note and "503" in note for note in evidence.notes
        )
    else:
        assert evidence.notes == []


def test_chunked_overflow_counts_both_job_and_step_downloads_toward_total_budget(
    monkeypatch,
):
    monkeypatch.setattr(github, "MAX_LOG_BYTES", 20)
    monkeypatch.setattr(github, "MAX_TOTAL_LOG_BYTES", 32)
    requested: list[str] = []

    class OverflowStream(httpx.SyncByteStream):
        def __iter__(self):
            yield b"whole job line\n12345"
            yield b"overflow\n"

    class StepOverflowStream(httpx.SyncByteStream):
        def __iter__(self):
            yield b"step line\n1234567890"

    def handler(request):
        requested.append(request.url.path)
        if request.url.path.endswith("/runs/10"):
            return response(run())
        if request.url.path.endswith("/attempts/1/jobs"):
            return response(
                {
                    "jobs": [
                        {
                            **job(20),
                            "steps": [
                                {"number": 2, "name": "Tests", "conclusion": "failure"}
                            ],
                        },
                        {
                            **job(21),
                            "steps": [
                                {"number": 1, "name": "Lint", "conclusion": "failure"}
                            ],
                        },
                    ]
                }
            )
        if request.url.path.endswith("/jobs/20/logs"):
            return httpx.Response(200, stream=OverflowStream())
        if request.url.path.endswith("/jobs/20/steps/2/logs"):
            return httpx.Response(200, stream=StepOverflowStream())
        pytest.fail(f"unexpected request to {request.url.path}")

    jobs = collect(handler, token="local-token").runs[0].attempts[0].jobs
    # Job 20 read 20 bytes from whole-job log + 12 bytes (remaining total budget)
    # from step log, exhausting the 32-byte total cap before job 21.
    assert jobs[0].log_scope == "failed_step"
    assert jobs[0].log_status == "truncated"
    assert jobs[0].log == "step line\n"
    assert jobs[1].log_status == "budget_exhausted"
    assert requested.count("/repos/org/repo/actions/jobs/21/logs") == 0


@pytest.mark.parametrize("step_body", [b"", b"a" * 25])
def test_chunked_overflow_keeps_job_log_when_step_log_empty_or_incomplete(
    monkeypatch, step_body
):
    monkeypatch.setattr(github, "MAX_LOG_BYTES", 20)

    class OverflowStream(httpx.SyncByteStream):
        def __iter__(self):
            yield b"complete line\npartia"
            yield b"l tail\n"

    class StepStream(httpx.SyncByteStream):
        def __iter__(self):
            if step_body:
                yield step_body

    def handler(request):
        if request.url.path.endswith("/runs/10"):
            return response(run())
        if request.url.path.endswith("/attempts/1/jobs"):
            return response(
                {
                    "jobs": [
                        {
                            **job(),
                            "steps": [
                                {"number": 2, "name": "Tests", "conclusion": "failure"}
                            ],
                        }
                    ]
                }
            )
        if request.url.path.endswith("/jobs/20/logs"):
            return httpx.Response(200, stream=OverflowStream())
        assert request.url.path.endswith("/jobs/20/steps/2/logs")
        return httpx.Response(200, stream=StepStream())

    item = collect(handler, token="local-token").runs[0].attempts[0].jobs[0]
    assert item.log_scope == "job"
    assert item.log_status == "truncated"
    assert item.log == "complete line\n"


@pytest.mark.parametrize("failure_kind", ["rate_limit", "request_budget", "timeout"])
def test_chunked_overflow_records_note_when_step_fallback_hits_limit_or_timeout(
    monkeypatch, failure_kind
):
    monkeypatch.setattr(github, "MAX_LOG_BYTES", 20)
    monkeypatch.setattr(github.time, "sleep", lambda _: None)

    class OverflowStream(httpx.SyncByteStream):
        def __iter__(self):
            yield b"complete line\npartia"
            yield b"l tail\n"

    def handler(request):
        if request.url.path.endswith("/runs/10"):
            return response(run())
        if request.url.path.endswith("/attempts/1/jobs"):
            return response(
                {
                    "jobs": [
                        {
                            **job(),
                            "steps": [
                                {"number": 2, "name": "Tests", "conclusion": "failure"}
                            ],
                        }
                    ]
                }
            )
        if request.url.path.endswith("/jobs/20/logs"):
            return httpx.Response(200, stream=OverflowStream())
        assert request.url.path.endswith("/jobs/20/steps/2/logs")
        if failure_kind == "rate_limit":
            return httpx.Response(429, headers={"Retry-After": "12"})
        if failure_kind == "timeout":
            raise httpx.ReadTimeout("timed out")
        pytest.fail("request budget should stop before contacting step endpoint")

    budget = 3 if failure_kind == "request_budget" else 300
    client = github.GitHubClient(
        httpx.Client(transport=httpx.MockTransport(handler)),
        token="local-token",
        request_budget=budget,
    )
    evidence = client.collect(github.Target("org/repo", "run", 10))
    item = evidence.runs[0].attempts[0].jobs[0]
    assert item.log_scope == "job"
    assert item.log_status == "truncated"
    assert item.log == "complete line\n"
    assert len(evidence.notes) == 1
    note = evidence.notes[0]
    assert "Job 20 failed-step log:" in note
    if failure_kind == "rate_limit":
        assert "rate limit" in note.lower()
    elif failure_kind == "request_budget":
        assert "request budget" in note.lower()
    else:
        assert "could not be reached" in note.lower()


@pytest.mark.parametrize(
    ("case", "step_requests", "status", "expected"),
    [
        ("recovered", 1, "downloaded", b"failure\n"),
        ("missing", 1, "interrupted", b"prefix\n"),
        ("bytes", 0, "interrupted", b"prefix\n"),
        ("requests", 0, "interrupted", b"prefix\n"),
        ("deadline", 0, "interrupted", b"prefix\n"),
        ("truncated", 1, "truncated", b"failure\nmo"),
    ],
)
def test_interrupted_job_log_tries_one_bounded_failed_step(
    monkeypatch, case, step_requests, status, expected
):
    now = 0.0
    monkeypatch.setattr(github.time, "monotonic", lambda: now)

    class InterruptedStream(httpx.SyncByteStream):
        def __iter__(self):
            nonlocal now
            yield b"prefix\n"
            if case == "deadline":
                now = github.COLLECTION_SECONDS
            raise httpx.ReadError("interrupted")

    requests = []

    def handler(request):
        requests.append(request.url.path)
        if "/steps/" not in request.url.path:
            return httpx.Response(200, stream=InterruptedStream())
        assert request.url.path.endswith("/steps/2/logs")
        if case == "missing":
            return httpx.Response(404)
        content = b"failure\nmore output" if case == "truncated" else b"failure\n"
        return httpx.Response(200, content=content)

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        client = GitHubClient(http, None, request_budget=1 if case == "requests" else 2)
        item = github.Job({**job(), "steps": [{"number": 2, "conclusion": "failure"}]})
        remaining = 7 if case == "bytes" else 17
        data, evidence_status, used = client._job_log(
            "/repos/org/repo", item, remaining, []
        )
    assert (data, evidence_status) == (expected, status)
    assert used == 7 + (len(expected) if case in {"recovered", "truncated"} else 0)
    assert used <= remaining
    assert len(requests) == 1 + step_requests
    assert item.log_scope == (
        "failed_step" if case in {"recovered", "truncated"} else "job"
    )


def test_chunked_exact_limit_eof_skips_step_fallback(monkeypatch):
    monkeypatch.setattr(github, "MAX_LOG_BYTES", 10)
    requested: list[str] = []

    class ExactStream(httpx.SyncByteStream):
        def __iter__(self):
            yield b"12345"
            yield b"67890"

    def handler(request):
        requested.append(request.url.path)
        if request.url.path.endswith("/runs/10"):
            return response(run())
        if request.url.path.endswith("/attempts/1/jobs"):
            return response(
                {
                    "jobs": [
                        {
                            **job(),
                            "steps": [
                                {"number": 2, "name": "Tests", "conclusion": "failure"}
                            ],
                        }
                    ]
                }
            )
        if request.url.path.endswith("/jobs/20/logs"):
            return httpx.Response(200, stream=ExactStream())
        pytest.fail(f"unexpected request to {request.url.path}")

    item = collect(handler, token="local-token").runs[0].attempts[0].jobs[0]
    assert item.log_scope == "job"
    assert item.log_status == "downloaded"
    assert item.log == "1234567890"
    assert requested.count("/repos/org/repo/actions/jobs/20/logs") == 1


def test_ignores_auth_on_every_hop_after_leaving_api():
    def handler(request):
        if request.url.host != "api.github.com":
            assert "authorization" not in request.headers
            return httpx.Response(
                302, headers={"Location": "https://api.github.com/final"}
            )
        if request.url.path == "/final":
            assert "authorization" not in request.headers
            return httpx.Response(200, content=b"local-token")
        if request.url.path.endswith("/logs"):
            return httpx.Response(
                302,
                headers={
                    "Location": "https://results.actions.githubusercontent.com/log"
                },
            )
        if request.url.path.endswith("/jobs"):
            return response({"jobs": [job()]})
        return response(run())

    evidence = collect(handler, token="local-token")
    assert evidence.runs[0].attempts[0].jobs[0].log == "[redacted]"


@pytest.mark.parametrize("status", [403, 404, 410])
def test_unavailable_logs_preserve_other_evidence(status):
    def handler(request):
        if request.url.path.endswith("/runs/10"):
            return response(run())
        if request.url.path.endswith("/jobs"):
            return response({"jobs": [job()]})
        return httpx.Response(status, text="sensitive response")

    evidence = collect(handler)
    assert evidence.runs[0].attempts[0].jobs[0].log_status == "unavailable"
    assert "Job 20" in evidence.notes[0]
    assert "sensitive" not in evidence.notes[0]


def test_missing_jobs_on_incomplete_run_preserve_run():
    def handler(request):
        if request.url.path.endswith("/jobs"):
            return httpx.Response(404)
        return response(run("queued"))

    evidence = collect(handler)
    assert evidence.runs[0].attempts == []
    assert len(evidence.notes) == 2


@pytest.mark.parametrize(
    ("status", "headers", "message"),
    [
        (401, {}, "rejected authentication"),
        (403, {}, "read permissions"),
        (403, {"x-ratelimit-remaining": "0"}, "rate limit"),
        (429, {"Retry-After": "7"}, "Wait 7 seconds"),
    ],
)
def test_api_errors_are_actionable_and_do_not_echo_response(status, headers, message):
    with pytest.raises(GitHubError, match=message) as error:
        collect(
            lambda _: httpx.Response(status, headers=headers, text="private"),
            token="private",
        )
    assert "private" not in str(error.value)


def test_anonymous_401_advises_providing_credentials():
    with pytest.raises(
        GitHubError,
        match=(
            r"GitHub requires authentication for this request\. "
            r"Provide GH_TOKEN or sign in with gh auth login\."
        ),
    ) as error:
        collect(lambda _: httpx.Response(401, text="private"), token=None)
    assert "Check your token" not in str(error.value)
    assert "private" not in str(error.value)


def test_rejects_foreign_pagination_url():
    def handler(request):
        assert request.url.host == "api.github.com"
        if request.url.path.endswith("/runs/10"):
            return response(run())
        return response(
            {"jobs": []}, headers={"Link": '<https://foreign.test/>; rel="next"'}
        )

    with pytest.raises(GitHubError, match="untrusted"):
        collect(handler)


def test_pagination_limit_preserves_partial_results(monkeypatch):
    monkeypatch.setattr(github, "MAX_PAGES", 1)

    def handler(request):
        if request.url.path.endswith("/runs/10"):
            return response(run())
        return response(
            {"jobs": [job(conclusion="success")]},
            headers={"Link": '<?page=2>; rel="next"'},
        )

    evidence = collect(handler)
    assert len(evidence.runs[0].attempts[0].jobs) == 1
    assert "Stopped listing jobs" in evidence.notes[0]


@pytest.mark.parametrize("total", [None, 2, 3])
def test_job_listing_checks_reported_total_across_pages(total):
    def handler(request):
        if request.url.path.endswith("/runs/10"):
            return response(run())
        if request.url.params.get("page") == "2":
            return response({"jobs": [job(21, conclusion="success")]})
        page = {"jobs": [job(conclusion="success")]}
        if total is not None:
            page["total_count"] = total
        return response(page, headers={"Link": '<?page=2>; rel="next"'})

    evidence = collect(handler)
    attempt = evidence.runs[0].attempts[0]
    assert [item.metadata["id"] for item in attempt.jobs] == [20, 21]
    assert attempt.inventory_complete is (total != 3)
    assert evidence.notes == (
        ["GitHub jobs listing is incomplete: received 2 of 3 reported rows."]
        if total == 3
        else []
    )


def test_token_precedence_and_gh_fallback(monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "first")
    monkeypatch.setenv("GITHUB_TOKEN", "second")
    assert github.github_token() == "first"
    monkeypatch.delenv("GH_TOKEN")
    assert github.github_token() == "second"
    monkeypatch.delenv("GITHUB_TOKEN")

    def gh(command, **kwargs):
        assert command == ["gh", "auth", "token", "--hostname", "github.com"]
        assert kwargs["capture_output"] is True
        return github.subprocess.CompletedProcess(command, 0, stdout="third\n")

    monkeypatch.setattr(github.subprocess, "run", gh)
    assert github.github_token() == "third"


def test_missing_gh_allows_anonymous_reads(monkeypatch):
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)

    def missing(*args, **kwargs):
        raise FileNotFoundError

    monkeypatch.setattr(github.subprocess, "run", missing)
    assert github.github_token() is None


@pytest.mark.parametrize("method", ["baseline_runs", "baseline_attempts"])
def test_baseline_rejects_boolean_metadata(method):
    def handler(request):
        return response({"total_count": True, "workflow_runs": []})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        client = GitHubClient(http)
        with pytest.raises(GitHubError, match="invalid|missing attempt"):
            if method == "baseline_runs":
                client.baseline_runs("org/repo", "main", "b" * 40)
            else:
                client.baseline_attempts("org/repo", github.Run(run(attempts=True), []))


@contextmanager
def mock_client(handler):
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        yield GitHubClient(http)


def single_failed_step_handler(log_response, step_response):
    def handler(request):
        if request.url.path.endswith("/runs/10"):
            return response(run())
        if request.url.path.endswith("/attempts/1/jobs"):
            return response(
                {
                    "jobs": [
                        {
                            **job(),
                            "steps": [
                                {"number": 2, "name": "Tests", "conclusion": "failure"}
                            ],
                        }
                    ]
                }
            )
        if request.url.path.endswith("/jobs/20/logs"):
            return log_response(request)
        assert request.url.path.endswith("/jobs/20/steps/2/logs")
        return step_response(request)

    return handler


def test_parse_target_rejects_malformed_ipv6_url():
    with pytest.raises(GitHubError, match="Expected an HTTPS github.com"):
        parse_target("https://[::1")


def test_response_wraps_http_error_and_stops_redirect_loops():
    def failing(request):
        raise httpx.DecodingError("bad encoding")

    with pytest.raises(GitHubError, match="could not be reached"):
        collect(failing)

    hops = 0

    def looping(request):
        nonlocal hops
        hops += 1
        return httpx.Response(
            302, headers={"Location": f"https://api.github.com/hop/{hops}"}
        )

    with pytest.raises(GitHubError, match="too many redirects"):
        collect(looping)
    assert hops == 6


@pytest.mark.parametrize(
    "location",
    [
        r"https://api.github.com/bad\path",
        "https://api.github.com/with space",
    ],
)
def test_rejects_invalid_redirect_urls(location):
    with pytest.raises(GitHubError, match="invalid redirect or pagination URL"):
        collect(lambda _: httpx.Response(302, headers={"Location": location}))


def test_rejects_invalid_pagination_link():
    def bad_link(request):
        if request.url.path.endswith("/runs/10"):
            return response(run())
        return response({"jobs": []}, headers={"Link": '<https://[::1>; rel="next"'})

    with pytest.raises(GitHubError, match="invalid redirect or pagination URL"):
        collect(bad_link)


def test_metadata_page_handles_timeout_and_stream_interruption(monkeypatch):
    now = 0.0
    monkeypatch.setattr(github.time, "monotonic", lambda: now)

    class SlowMetadata(httpx.SyncByteStream):
        def __iter__(self):
            nonlocal now
            now += 31
            yield b'{"id": 10}'

    with pytest.raises(GitHubError, match="metadata download timed out") as timed_out:
        collect(lambda _: httpx.Response(200, stream=SlowMetadata()))
    assert timed_out.value.partial is True

    now = 0.0

    class BrokenMetadata(httpx.SyncByteStream):
        def __iter__(self):
            raise httpx.ReadError("interrupted")
            yield b""

    with pytest.raises(GitHubError, match="stream was interrupted") as interrupted:
        collect(lambda _: httpx.Response(200, stream=BrokenMetadata()))
    assert interrupted.value.partial is True


@pytest.mark.parametrize(
    ("headers", "content", "limit", "match"),
    [
        ({}, b'{"id": 100000}', 8, "exceeded the response size limit"),
        ({"Content-Encoding": "gzip"}, b"", 1024, "unsupported metadata encoding"),
        ({}, b"[]", 1024, "invalid metadata"),
        ({}, b"{not-json", 1024, "invalid metadata"),
    ],
)
def test_metadata_page_rejects_oversized_encoded_or_invalid_json(
    monkeypatch, headers, content, limit, match
):
    monkeypatch.setattr(github, "MAX_METADATA_BYTES", limit)
    with pytest.raises(GitHubError, match=match):
        collect(lambda _: httpx.Response(200, headers=headers, content=content))


def test_baseline_runs_rejects_over_thirty_runs_and_over_three_pages():
    sha = "a" * 40
    with mock_client(lambda _: response({"total_count": 31, "workflow_runs": []})) as c:
        with pytest.raises(GitHubError, match="exceeded thirty runs"):
            c.baseline_runs("org/repo", "main", sha)

    pages = 0

    def four_pages(request):
        nonlocal pages
        pages += 1
        return response(
            {"total_count": 10, "workflow_runs": []},
            headers={"Link": f'<?page={pages + 1}>; rel="next"'},
        )

    with mock_client(four_pages) as client:
        with pytest.raises(GitHubError, match="exceeded thirty runs"):
            client.baseline_runs("org/repo", "main", sha)
    assert pages == 3


@pytest.mark.parametrize(
    ("path", "sha", "payload", "match"),
    [
        ("../evil.yml", "a" * 40, {}, "could not be verified"),
        (".github/workflows/ci.yml", "short", {}, "could not be verified"),
        (".github/workflows/ci.yml", "a" * 40, {}, "contents are unavailable"),
        (
            ".github/workflows/ci.yml",
            "a" * 40,
            {
                "type": "file",
                "encoding": "base64",
                "content": github.base64.b64encode(b"x" * 201).decode("ascii"),
                "sha": "a" * 40,
            },
            "could not be verified",
        ),
        (
            ".github/workflows/ci.yml",
            "a" * 40,
            {"type": "file", "encoding": "base64", "content": "!!!", "sha": "a" * 40},
            "could not be verified",
        ),
        (
            ".github/workflows/ci.yml",
            "a" * 40,
            {
                "type": "file",
                "encoding": "base64",
                "content": github.base64.b64encode(b"ok").decode("ascii"),
                "sha": "0" * 40,
            },
            "could not be verified",
        ),
    ],
)
def test_workflow_file_rejects_invalid_inputs_and_payloads(
    monkeypatch, path, sha, payload, match
):
    monkeypatch.setattr(github, "MAX_WORKFLOW_BYTES", 200)
    with mock_client(lambda _: response(payload)) as client:
        with pytest.raises(GitHubError, match=match):
            client.workflow_file("org/repo", path, sha)


def test_merge_parents_and_baseline_attempts_validate_payloads():
    with mock_client(lambda _: response({"parents": [{"sha": 123}]})) as client:
        with pytest.raises(GitHubError, match="invalid merge parents"):
            client.merge_parents("org/repo", "a" * 40)

    def unexpected_request(request):
        pytest.fail(f"unexpected request {request.url}")

    with mock_client(unexpected_request) as client:
        for bad_attempts in (0, 4):
            with pytest.raises(GitHubError, match="exceeds three attempts"):
                client.baseline_attempts(
                    "org/repo", github.Run(run(attempts=bad_attempts), [])
                )

    with mock_client(lambda _: response({"total_count": 1000, "jobs": []})) as client:
        with pytest.raises(GitHubError, match="listing was incomplete"):
            client.baseline_attempts("org/repo", github.Run(run(), []))


def test_list_validates_total_count_and_notes_github_cap():
    with pytest.raises(GitHubError, match="invalid evidence count"):
        collect(
            lambda r: (
                response(run())
                if r.url.path.endswith("/runs/10")
                else response({"total_count": "many", "jobs": []})
            )
        )

    evidence = collect(
        lambda r: (
            response(run())
            if r.url.path.endswith("/runs/10")
            else response({"total_count": 1000, "jobs": []})
        )
    )
    assert any("capped the jobs listing" in note for note in evidence.notes)


def test_binary_log_at_cap_returns_unsupported_content(monkeypatch):
    monkeypatch.setattr(github, "MAX_LOG_BYTES", 5)
    with mock_client(lambda _: httpx.Response(200, content=b"ab\x00de")) as client:
        raw, status, downloaded = client.baseline_log(
            "org/repo", github.Job({"id": 20}), 5, []
        )
        assert (raw, status, downloaded) == (b"ab\x00de", "unsupported_content", 5)
        assert client.log_text(raw, status) == ""


def test_step_fallback_skips_when_total_budget_exhausted_and_recovers_422(
    monkeypatch,
):
    monkeypatch.setattr(github, "MAX_LOG_BYTES", 5)
    monkeypatch.setattr(github, "MAX_TOTAL_LOG_BYTES", 5)
    step_called = False

    class ChunkedJobLog(httpx.SyncByteStream):
        def __iter__(self):
            yield b"123456789"

    def fail_if_step_called(_):
        nonlocal step_called
        step_called = True
        return httpx.Response(200, content=b"step")

    evidence = collect(
        single_failed_step_handler(
            lambda _: httpx.Response(200, stream=ChunkedJobLog()),
            fail_if_step_called,
        )
    )
    assert step_called is False
    assert evidence.runs[0].attempts[0].jobs[0].log_status == "truncated"

    monkeypatch.setattr(github, "MAX_TOTAL_LOG_BYTES", 50)
    evidence = collect(
        single_failed_step_handler(
            lambda _: httpx.Response(200, content=b"a\nb\nc\n"),
            lambda _: httpx.Response(422),
        )
    )
    item = evidence.runs[0].attempts[0].jobs[0]
    assert (item.log_status, item.log_scope, item.log) == ("truncated", "job", "a\nb\n")
    assert len(evidence.notes) == 1
    assert "Job 20 failed-step log: GitHub returned HTTP 422." in evidence.notes[0]


@pytest.mark.parametrize(
    ("route", "payload", "match"),
    [
        (
            "actions/runs/10",
            {"id": 10, "run_attempt": 1},
            "unexpected evidence metadata",
        ),
        ("actions/runs/10/attempts/3", run(attempts=1), "attempt does not exist"),
        (
            "pull/12",
            {"number": 12, "head": {"sha": None}, "base": {"sha": "base"}},
            "head and base SHAs",
        ),
    ],
)
def test_collect_rejects_missing_or_invalid_run_and_pr_metadata(route, payload, match):
    with pytest.raises(GitHubError, match=match):
        collect(lambda _: response(payload), route)


def test_collect_associated_pr_notes_404_and_propagates_401():
    def pr_404(request):
        if request.url.path.endswith("/runs/10"):
            return response(run(pull_requests=[{"number": 12}]))
        if request.url.path.endswith("/pulls/12"):
            return httpx.Response(404)
        return response({"jobs": []})

    evidence = collect(pr_404)
    assert evidence.pull_request is None
    assert any("Associated PR:" in note for note in evidence.notes)

    def pr_401(request):
        if request.url.path.endswith("/runs/10"):
            return response(run(pull_requests=[{"number": 12}]))
        return httpx.Response(401)

    with pytest.raises(GitHubError, match="authentication"):
        collect(pr_401)


def test_pr_discovery_filters_branch_recovers_partial_error_and_propagates_401(
    monkeypatch,
):
    monkeypatch.setattr(github.time, "sleep", lambda _: None)
    pr = {
        "number": 12,
        "head": {"sha": "head", "ref": "feature"},
        "base": {"sha": "base"},
        "merge_commit_sha": "merge",
    }

    def pr_partial_and_branch_filter(request):
        if request.url.path.endswith("/pulls/12"):
            return response(pr)
        if request.url.path.endswith("/actions/runs"):
            if request.url.params.get("head_sha") == "head":
                return response(
                    {
                        "workflow_runs": [
                            run(id=15, head_sha="head", head_branch="other"),
                        ]
                    }
                )
            return httpx.Response(503)
        return response({"jobs": []})

    evidence = collect(pr_partial_and_branch_filter, "pull/12")
    assert evidence.runs == []
    assert any("Workflow discovery for merge:" in note for note in evidence.notes)
    assert any("No associated workflow runs" in note for note in evidence.notes)

    def pr_discovery_401(request):
        if request.url.path.endswith("/pulls/12"):
            return response(pr)
        return httpx.Response(401)

    with pytest.raises(GitHubError, match="authentication"):
        collect(pr_discovery_401, "pull/12")
