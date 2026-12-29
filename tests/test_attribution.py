import httpx
import pytest

from failmatrix.attribution import _fetches_refspec, attribute_failures
from failmatrix.github import (
    Attempt,
    Evidence,
    GitHubClient,
    GitHubError,
    Job,
    Run,
    Target,
)
from failmatrix.grouping import group_failures

HEAD, BASE, MERGE = ("1" * 40, "2" * 40, "3" * 40)
ROOT = "/repos/org/repo"
PATH = ".github/workflows/tests.yml"
LOG = "FAILED tests/test_cart.py::test_checkout - AssertionError: expected cart"


def metadata(job_id, outcome, **overrides):
    return {
        "id": job_id,
        "name": "test (ubuntu, 3.11)",
        "labels": ["ubuntu-latest"],
        "status": "completed",
        "conclusion": outcome,
        "started_at": "2026-01-01T10:00:00Z"
        if job_id >= 200
        else "2026-01-01T12:00:00Z",
        "completed_at": "2026-01-01T11:00:00Z",
        "steps": [
            {"name": "Checkout", "number": 1, "conclusion": "success"},
            {"name": "Run tests", "number": 2, "conclusion": outcome},
        ],
        **overrides,
    }


def pr_evidence(rerun=False, *, pr_jobs=None):
    run = {
        "id": 10,
        "workflow_id": 7,
        "path": PATH,
        "head_sha": HEAD,
        "event": "pull_request",
        "status": "completed",
        "pull_requests": [{"number": 5, "head": {"sha": HEAD}, "base": {"sha": BASE}}],
    }
    first = pr_jobs or [Job(metadata(100, "failure"), "downloaded", LOG)]
    attempts = [Attempt(1, run, first)]
    if rerun:
        attempts.append(Attempt(2, run, [Job(metadata(101, "success"))]))
    pr = {
        "number": 5,
        "head": {"sha": HEAD},
        "base": {"sha": BASE, "ref": "main"},
        "merge_commit_sha": MERGE,
    }
    return Evidence(Target("org/repo", "pr", 5), pr, [Run(run, attempts)])


def exercise(
    *,
    jobs=None,
    previous=None,
    logs=None,
    changed_blob=False,
    overrides=None,
    rerun=False,
    unavailable=False,
    evidence=None,
    parents=None,
):
    requests = []
    baseline = {
        "id": 20,
        "workflow_id": 7,
        "path": PATH,
        "head_sha": BASE,
        "head_branch": "main",
        "event": "push",
        "status": "completed",
        "run_attempt": 2 if previous is not None else 1,
        **(overrides or {}),
    }

    def handler(request):
        requests.append(request.url)
        assert request.method == "GET"
        path = request.url.path
        if path == f"{ROOT}/actions/runs":
            assert dict(request.url.params) == {
                "branch": "main",
                "head_sha": BASE,
                "event": "push",
                "per_page": "10",
            }
            if unavailable:
                return httpx.Response(403)
            return httpx.Response(
                200, json={"workflow_runs": [baseline], "total_count": 1}
            )
        if path == f"{ROOT}/commits/{MERGE}" and parents is not None:
            return httpx.Response(
                200, json={"parents": [{"sha": sha} for sha in parents]}
            )
        if path == f"{ROOT}/contents/{PATH}":
            ref = request.url.params["ref"]
            assert ref in {MERGE, BASE}
            sha = "different" if changed_blob and ref == BASE else "same-blob"
            return httpx.Response(200, json={"type": "file", "sha": sha})
        if path == f"{ROOT}/actions/runs/20/attempts/1":
            return httpx.Response(200, json=baseline)
        if path.endswith("/attempts/1/jobs") and previous is not None:
            return httpx.Response(200, json={"jobs": previous})
        if path.endswith("/jobs"):
            return httpx.Response(
                200,
                json={"jobs": jobs if jobs is not None else [metadata(200, "success")]},
            )
        if path.endswith("/logs") and logs is not None:
            value = logs[int(path.split("/")[-2])]
            if isinstance(value, int):
                return httpx.Response(value, text="private payload")
            return httpx.Response(200, content=value.encode())
        pytest.fail(f"Unexpected request: {path}")

    evidence = evidence or pr_evidence(rerun)
    grouping, _ = group_failures(evidence)
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        result = attribute_failures(evidence, grouping, GitHubClient(http, "private"))
    assert result.base_sha == BASE
    assert len(result.verdicts) == 1
    return result.verdicts[0], requests


def test_passing_exact_base_config_suggests_regression():
    verdict, requests = exercise()
    assert verdict.verdict == "suspected PR regression"
    (ref,) = verdict.baselines
    assert ref.relation == "passing_baseline"
    assert ref.pr_job_id == 100
    assert ref.workflow_blob_sha == "same-blob"
    assert ref.sha == BASE and ref.url.endswith("/20/job/200")
    assert not any(url.path.endswith("/logs") for url in requests)


@pytest.mark.parametrize(
    "parents, supported", [((BASE, HEAD), True), ((HEAD, BASE), False)]
)
def test_fork_checkout_requires_exact_merge_parents(parents, supported):
    evidence = pr_evidence()
    evidence.runs[0].metadata["pull_requests"] = []
    job = evidence.runs[0].attempts[0].jobs[0]
    job.log = (
        f'[command]"C:\\Program Files\\Git\\bin\\git.exe" -c protocol.version=2 fetch '
        f"origin +{MERGE}:refs/remotes/pull/5/merge\n"
        '[command]"C:\\Program Files\\Git\\bin\\git.exe" checkout --force '
        "refs/remotes/pull/5/merge\n"
        f"[command]git log -1 --format=%H\n{MERGE}\n{LOG}"
    )
    verdict, requests = exercise(evidence=evidence, parents=parents)
    assert any(item.path.endswith(f"/commits/{MERGE}") for item in requests)
    if supported:
        assert verdict.verdict == "suspected PR regression"
        assert verdict.baselines[0].relation == "passing_baseline"
    else:
        assert verdict.verdict == "inconclusive"
        assert not verdict.baselines


@pytest.mark.parametrize(
    "prefix, expected",
    [
        ("fetch", True),
        ("-c protocol.version=2 -c custom.value=a=b fetch", True),
        ("-c missing fetch", False),
        ("-c =value fetch", False),
        ("-c key= fetch", False),
        ("fetch-pack", False),
        ("status fetch", False),
        ("-c protocol.version=2 " * 3000 + "fetch", True),
        ("-c protocol.version=2 " * 3000 + "status", False),
    ],
)
def test_fetch_requires_subcommand_and_exact_refspec(prefix, expected):
    refspec = f"+{MERGE}:refs/remotes/pull/5/merge"
    assert _fetches_refspec(f"{prefix} origin {refspec}", refspec) is expected
    assert not _fetches_refspec(f"{prefix} origin {refspec}-other", refspec)


def test_matching_failure_preserves_fingerprint_and_excerpt():
    verdict, _ = exercise(jobs=[metadata(200, "failure")], logs={200: LOG})
    assert verdict.verdict == "observed pre-existing failure"
    (ref,) = verdict.baselines
    assert ref.relation == "matching_baseline_failure"
    assert ref.fingerprint
    assert ref.excerpt == "AssertionError: expected cart"


def test_baseline_reasons_match_the_comparison_outcome():
    matching, _ = exercise(jobs=[metadata(200, "failure")], logs={200: LOG})
    assert matching.verdict == "observed pre-existing failure"
    assert "Baseline failure fingerprint differs." not in matching.reasons
    assert (
        "A comparable base job reproduced the exact failure before the PR job."
        in matching.reasons
    )

    differing, _ = exercise(jobs=[metadata(200, "failure")], logs={200: LOG + " twice"})
    assert differing.verdict == "inconclusive"
    assert differing.baselines[0].relation == "different_failure"
    assert "Baseline failure fingerprint differs." in differing.reasons

    unavailable, _ = exercise(jobs=[metadata(200, "failure")], logs={200: 403})
    assert unavailable.verdict == "inconclusive"
    assert unavailable.baselines[0].relation == "insufficient_baseline_log"
    assert "Baseline failure fingerprint differs." not in unavailable.reasons
    assert unavailable.reasons


@pytest.mark.parametrize(
    ("kwargs", "relation"),
    [
        ({"changed_blob": True}, "incompatible_configuration"),
        (
            {"jobs": [metadata(200, "success", labels=["windows-latest"])]},
            "incompatible_execution",
        ),
        (
            {"jobs": [metadata(200, "success", completed_at="2026-01-02T11:00:00Z")]},
            "incompatible_execution",
        ),
        ({"jobs": [metadata(200, "success", steps=[])]}, "incompatible_execution"),
        ({"jobs": []}, "unverified_attempt"),
        ({"overrides": {"status": "in_progress"}}, "unverified_attempt"),
        (
            {"jobs": [metadata(200, "failure")], "logs": {200: 403}},
            "insufficient_baseline_log",
        ),
        (
            {"jobs": [metadata(200, "failure")], "logs": {200: LOG + " twice"}},
            "different_failure",
        ),
    ],
)
def test_incomplete_or_incompatible_evidence_is_never_a_pass(kwargs, relation):
    verdict, _ = exercise(**kwargs)
    assert verdict.verdict == "inconclusive"
    assert verdict.baselines[0].relation == relation
    assert "private payload" not in str(verdict)


@pytest.mark.parametrize(
    "kwargs", [{"unavailable": True}, {"overrides": {"head_sha": HEAD}}]
)
def test_no_exact_accessible_runs_is_inconclusive(kwargs):
    verdict, _ = exercise(**kwargs)
    assert verdict.verdict == "inconclusive"
    assert verdict.baselines == []


def test_base_rerun_with_pass_and_matching_failure_is_possible_flaky():
    verdict, _ = exercise(previous=[metadata(201, "failure")], logs={201: LOG})
    assert verdict.verdict == "possible flaky behavior"
    assert [ref.relation for ref in verdict.baselines] == [
        "matching_baseline_failure",
        "passing_baseline",
    ]


def test_passing_pr_rerun_is_separate_evidence_even_without_base_access():
    verdict, _ = exercise(rerun=True, unavailable=True)
    assert verdict.verdict == "possible flaky behavior"
    assert verdict.pr_reruns[0].relation == "passing_pr_rerun"
    assert verdict.pr_reruns[0].attempt == 2


def test_a_pass_does_not_override_a_missing_baseline_log_on_another_attempt():
    verdict, _ = exercise(previous=[metadata(201, "failure")], logs={201: 404})
    assert verdict.verdict == "inconclusive"
    assert {ref.relation for ref in verdict.baselines} == {
        "passing_baseline",
        "insufficient_baseline_log",
    }


def test_a_skipped_baseline_failure_step_cannot_support_a_pass():
    skipped = metadata(200, "success")
    skipped["steps"][-1]["conclusion"] = "skipped"
    verdict, _ = exercise(jobs=[skipped])
    assert verdict.verdict == "inconclusive"


def test_redacted_baseline_log_cannot_supply_a_fingerprint_or_excerpt():
    verdict, _ = exercise(
        jobs=[metadata(200, "failure")],
        logs={200: LOG + " TOKEN=opaque-baseline-secret"},
    )
    assert verdict.verdict == "inconclusive"
    assert verdict.baselines[0].fingerprint is None
    assert verdict.baselines[0].excerpt is None
    assert "opaque-baseline-secret" not in str(verdict)


def test_passing_and_failing_matrix_jobs_do_not_imply_flaky_reruns():
    windows = {"name": "test (windows, 3.11)", "labels": ["windows-latest"]}
    pr = pr_evidence(
        pr_jobs=[
            Job(metadata(100, "failure"), "downloaded", LOG),
            Job(metadata(101, "failure", **windows), "downloaded", LOG),
        ]
    )
    verdict, _ = exercise(
        evidence=pr,
        jobs=[metadata(200, "success"), metadata(201, "failure", **windows)],
        logs={201: LOG},
    )
    assert verdict.verdict == "observed pre-existing failure"
    assert {ref.relation for ref in verdict.baselines} == {
        "passing_baseline",
        "matching_baseline_failure",
    }


def test_shared_baseline_requests_and_logs_are_cached_across_occurrences():
    pr = pr_evidence(
        pr_jobs=[
            Job(metadata(100, "failure"), "downloaded", LOG),
            Job(metadata(101, "failure"), "downloaded", LOG),
        ]
    )
    verdict, requests = exercise(
        evidence=pr,
        jobs=[metadata(200, "failure")],
        logs={200: LOG},
    )
    assert verdict.verdict == "observed pre-existing failure"
    assert [ref.pr_job_id for ref in verdict.baselines] == [100, 101]
    assert sum(url.path.endswith("/logs") for url in requests) == 1
    assert len(requests) == 5


def test_baseline_reader_never_exceeds_request_budget():
    count = 0

    def handler(request):
        nonlocal count
        count += 1
        assert request.method == "GET"
        return httpx.Response(200, json={"workflow_runs": []})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        client = GitHubClient(http, request_budget=1)
        assert client.baseline_runs("org/repo", "main", BASE) == []
        with pytest.raises(GitHubError, match="request budget"):
            client.baseline_runs("org/repo", "main", BASE)
    assert count == 1
