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

from dataclasses import asdict
from pathlib import Path

import pytest

from failmatrix.github import Attempt, Evidence, Job, Run, Target
from failmatrix.grouping import group_failures

HEAD = "1" * 40
MERGE = "2" * 40
OLD = "3" * 40
BASE = "4" * 40
ROOT = "https://github.com/org/repo/actions/runs"
LOG = (Path(__file__).parent / "fixtures" / "pytest_failure.log").read_text(
    encoding="utf-8"
)


def failed_job(job_id, log=LOG, status="downloaded", name="Linux / Python 3.11"):
    return Job({"id": job_id, "name": name}, status, log)


def workflow(run_id, jobs, *, sha=HEAD, workflow_id=10, number=1):
    return Run(
        {
            "id": run_id,
            "head_sha": sha,
            "workflow_id": workflow_id,
            "name": f"Workflow {workflow_id}",
            "workflow_url": f"https://api.github.com/repos/org/repo/actions/workflows/{workflow_id}",
        },
        [Attempt(number, {"head_sha": sha}, jobs)],
    )


def evidence(*runs, head=HEAD):
    return Evidence(
        Target("org/repo", "pr", 42),
        {
            "number": 42,
            "head": {"sha": head},
            "base": {"sha": BASE},
            "merge_commit_sha": MERGE,
        },
        list(runs),
    )


def test_cleanup_errors_do_not_split_the_same_pytest_summary():
    summary = "FAILED tests/test_a.py::test_alpha - failed check\n"
    jobs = [
        failed_job(1, summary),
        failed_job(2, summary + "ValueError: cleanup failed\n"),
    ]

    report, _ = group_failures(evidence(workflow(100, jobs)))

    assert report.unique_failure_count == 1
    assert report.groups[0].occurrence_count == 2


def test_duplicates_preserve_workflow_attempt_job_and_excerpt_across_a_matrix():
    windows = LOG.replace(
        "/home/runner/work/shop/shop/tests/test_cart.py",
        r"D:\a\shop\shop\tests\test_cart.py",
    ).replace("line 42", "line 50")
    linux = workflow(100, [failed_job(1), failed_job(2, name="Linux / Python 3.14")])
    linux.attempts.append(Attempt(2, {"head_sha": HEAD}, [failed_job(3)]))
    other = workflow(
        101,
        [failed_job(4, windows, name="Windows / Python 3.13")],
        workflow_id=20,
        sha=MERGE,
    )
    other.attempts[0].jobs[0].metadata["labels"] = ["windows-latest"]

    report, _ = group_failures(evidence(other, linux))
    assert report.occurrence_count == 4
    assert report.unique_failure_count == 1
    assert report.ungrouped_occurrence_count == 0
    (group,) = report.groups
    assert group.occurrence_count == 4
    assert [(item.run_id, item.attempt, item.job_id) for item in group.occurrences] == [
        (100, 1, 1),
        (100, 1, 2),
        (100, 2, 3),
        (101, 1, 4),
    ]
    windows_job = group.occurrences[-1]
    assert windows_job.job_name == "Windows / Python 3.13"
    assert windows_job.runner_labels == ("windows-latest",)
    assert windows_job.workflow_name == "Workflow 20"
    assert windows_job.workflow_id == 20
    assert windows_job.workflow_url.endswith("/workflows/20")
    assert windows_job.run_url == f"{ROOT}/101"
    assert windows_job.attempt_url == f"{ROOT}/101/attempts/1"
    assert windows_job.job_url == f"{ROOT}/101/job/4"
    assert windows_job.evidence_excerpt == "AssertionError: expected 200, got 503"
    assert asdict(report) == asdict(group_failures(evidence(linux, other))[0])


@pytest.mark.parametrize("node_id", [None, "tests/test_helper.py::test_helper"])
def test_pytest_callers_group_by_the_failing_frame(node_id):
    log = (
        "tests/test_a.py:10: in test_helper\n"
        "src/mod.py:42: in helper\n"
        "E   AssertionError: expected 2\n"
    )
    if node_id:
        log += f"FAILED {node_id}\n"
    other = log.replace("test_a.py", "test_b.py")
    run = workflow(100, [failed_job(1, log), failed_job(2, other)])
    report, _ = group_failures(evidence(run))
    (group,) = report.groups
    assert group.occurrence_count == 2
    assert all(item.test_id == node_id for item in group.occurrences)


def test_trailing_javascript_frames_do_not_override_the_python_failure():
    log = (
        "tests/test_a.py:10: in test_helper\n"
        "src/mod.py:42: in helper\n"
        "E   AssertionError: expected 2\n"
        "    at run (src/index.js:3:4)"
    )
    other = log.replace("index.js", "main.js")
    vendored = log.replace("src/mod.py", "site-packages/mod.py")
    run = workflow(
        100, [failed_job(1, log), failed_job(2, other), failed_job(3, vendored)]
    )
    report, _ = group_failures(evidence(run))
    (group,) = report.groups
    assert [item.job_id for item in group.occurrences] == [1, 2]
    assert [item.reason for item in report.ungrouped] == ["insufficient_evidence"]


def test_internal_and_vendored_frames_do_not_support_grouping():
    logs = [
        "pkg/site-packages/mod.py:42: in helper\nE   AssertionError: expected 2",
        '  File "<frozen importlib>", line 42\nAssertionError: expected 2',
        "Error: Cannot find module 'x'\n    at load (node:internal/load.js:1:2)",
    ]
    run = workflow(100, [failed_job(i, log) for i, log in enumerate(logs, 1)])
    report, _ = group_failures(evidence(run))
    assert [item.reason for item in report.ungrouped] == ["insufficient_evidence"] * 3


def test_javascript_callers_group_by_the_first_frame():
    log = (
        "Error: Cannot find module 'x'\n"
        "    at load (src/load.js:1:2)\n"
        "    at run (src/index.js:3:4)"
    )
    other = log.replace("index.js", "main.js")
    run = workflow(100, [failed_job(1, log), failed_job(2, other)])
    report, _ = group_failures(evidence(run))
    (group,) = report.groups
    assert group.occurrence_count == 2


def test_distinct_errors_and_test_ids_do_not_share_a_group():
    run = workflow(
        100,
        [
            failed_job(1),
            failed_job(2, LOG.replace("got 503", "got 504")),
            failed_job(3, LOG.replace("test_checkout", "test_payment")),
        ],
    )
    report, _ = group_failures(evidence(run))
    assert report.unique_failure_count == 3
    assert len({group.group_id for group in report.groups}) == 3
    assert all(group.occurrence_count == 1 for group in report.groups)


def test_unknown_incomplete_and_weak_failures_are_retained_individually():
    run = workflow(
        100,
        [
            failed_job(1, None, "unavailable"),
            failed_job(2, LOG, "truncated"),
            failed_job(3, "##[error]Unexpected result"),
            failed_job(4, "##[error]Unexpected result"),
            failed_job(5, "Error: connection reset by peer"),
            failed_job(6, "Error: connection reset by peer"),
            failed_job(7, "FAILED tests/test_cart.py::test_checkout"),
            failed_job(8, "##[error]Process completed with exit code 1."),
            failed_job(9, None, "unsupported_encoding"),
        ],
    )
    report, classified = group_failures(evidence(run))
    assert report.groups == []
    assert report.occurrence_count == report.ungrouped_occurrence_count == 9
    assert report.unique_failure_count == 0
    assert classified[(100, 1, 2)].category == "test"
    assert [item.reason for item in report.ungrouped] == [
        "unavailable",
        "truncated",
        "unknown_failure",
        "unknown_failure",
        "insufficient_evidence",
        "insufficient_evidence",
        "insufficient_evidence",
        "insufficient_evidence",
        "unsupported_encoding",
    ]
    assert [item.occurrence.job_id for item in report.ungrouped] == list(range(1, 10))


def test_only_current_verified_pr_revision_can_be_grouped():
    current = workflow(100, [failed_job(1)])
    current.attempts.append(Attempt(2, {"head_sha": OLD}, [failed_job(2)]))
    stale = workflow(101, [failed_job(3)], sha=OLD)
    conflicting = workflow(102, [failed_job(4)])
    conflicting.metadata["pull_requests"] = [{"number": 99}]
    no_sha = workflow(103, [failed_job(5)])
    no_sha.attempts[0].metadata.clear()
    report, _ = group_failures(evidence(current, stale, conflicting, no_sha))
    assert [item.job_id for item in report.groups[0].occurrences] == [1]
    assert {item.reason for item in report.ungrouped} == {"unverified_revision"}
    assert len(report.ungrouped) == 4

    direct = Evidence(Target("org/repo", "run", 100), runs=[current])
    report, _ = group_failures(direct)
    assert report.revision is None
    assert report.unique_failure_count == 1
    assert report.groups[0].occurrences[0].job_id == 1
    assert report.ungrouped_occurrence_count == 1
    assert report.ungrouped[0].occurrence.job_id == 2


def test_group_id_changes_with_revision_and_ignores_duplicate_api_records():
    run = workflow(100, [failed_job(1), failed_job(1)])
    first, _ = group_failures(evidence(run, run))
    other = workflow(101, [failed_job(2)], sha=OLD)
    updated, _ = group_failures(evidence(other, head=OLD))
    assert first.occurrence_count == 1
    assert first.groups[0].fingerprint == updated.groups[0].fingerprint
    assert first.groups[0].group_id != updated.groups[0].group_id


def test_non_test_source_diagnostics_can_group():
    log = "src/module.py:7:1: F401 imported but unused"
    run = workflow(100, [failed_job(1, log), failed_job(2, log.replace(":7:", ":9:"))])
    report, _ = group_failures(evidence(run))
    assert report.groups[0].category == "lint"
    assert report.groups[0].occurrence_count == 2


def test_cross_platform_diagnostic_paths_group_and_keep_display_text():
    win_log = r"pkg\module.py:9: error: Incompatible types [assignment]"
    linux_log = "pkg/module.py:19: error: Incompatible types [assignment]"
    other_file_log = "pkg/other.py:19: error: Incompatible types [assignment]"
    run = workflow(
        100,
        [
            failed_job(1, win_log, name="Windows / mypy"),
            failed_job(2, linux_log, name="Linux / mypy"),
            failed_job(3, other_file_log, name="Linux / mypy other"),
        ],
    )
    report, _ = group_failures(evidence(run))
    assert report.unique_failure_count == 2
    by_count = sorted(report.groups, key=lambda g: g.occurrence_count, reverse=True)
    grouped, separate = by_count
    assert grouped.category == "typecheck"
    assert grouped.occurrence_count == 2
    assert [o.evidence_excerpt for o in grouped.occurrences] == [win_log, linux_log]
    assert separate.occurrence_count == 1
    assert separate.occurrences[0].evidence_excerpt == other_file_log


def test_boolean_pr_number_gives_no_revision():
    data = evidence(workflow(100, [failed_job(1)]))
    data.pull_request["number"] = True
    report, _ = group_failures(data)
    assert report.revision is None


def test_bazel_failures_group_by_target_and_outcome_without_action_counts():
    target = "//tests/math:sum_test (Aborted)"
    summary = "INFO: Build completed, 1 test FAILED, 24240 total actions"
    log = f"FAIL: {target}\n{summary}"
    detail = f"FAIL: {target}\nAssertionError: expected 3\n{summary}"
    run = workflow(
        100,
        [
            failed_job(1, log),
            failed_job(2, log.replace("24240", "24241")),
            failed_job(3, log.replace(":sum_test", ":other_test")),
            failed_job(4, log.replace("Aborted", "Timed out")),
            failed_job(5, detail),
            failed_job(6, detail.replace("24240", "24241")),
            failed_job(7, detail.replace(":sum_test", ":")),
            failed_job(8, log.replace("sum_test", "[redacted]")),
            failed_job(9, "FAIL: test_add (example.Class)"),
        ],
    )
    report, _ = group_failures(evidence(run))
    assert [item.occurrence.job_id for item in report.ungrouped] == [7, 8, 9]
    assert all(item.reason == "insufficient_evidence" for item in report.ungrouped)
    assert sorted(
        [item.job_id for item in group.occurrences] for group in report.groups
    ) == [[1, 2], [3], [4], [5, 6]]


def test_bazel_external_repo_prefixes_and_invalid_lines():
    summary = "INFO: Build completed, 1 test FAILED, 24240 total actions"
    ext_timeout = f"FAIL: @repo//pkg:target (Timed out)\n{summary}"
    run = workflow(
        100,
        [
            failed_job(1, ext_timeout),
            failed_job(2, ext_timeout.replace("24240", "24241")),
            failed_job(3, f"FAIL: @@repo//pkg:target (Aborted)\n{summary}"),
            failed_job(4, f"FAIL: @@repo//:root_target (Aborted)\n{summary}"),
            failed_job(
                5, f"FAIL: @@rules_python~0.31.0//pkg:target (Aborted)\n{summary}"
            ),
            failed_job(6, f"FAIL: @@repo+ext//pkg:target (Aborted)\n{summary}"),
            failed_job(
                7,
                f"FAIL: @repo//pkg:target (Timed out)\nAssertionError: bad\n{summary}",
            ),
            failed_job(
                8,
                f"ERROR: //pkg:target (Aborted)\nAssertionError: bad\n{summary}",
            ),
            failed_job(
                9,
                f"ERROR: @repo//pkg:target (Aborted)\nAssertionError: bad\n{summary}",
            ),
            failed_job(10, f"FAIL: //pkg:target ( Timed out )\n{summary}"),
            failed_job(11, f"FAIL: //pkg:target (   )\n{summary}"),
            failed_job(12, f"FAIL: //pkg:target (\t)\n{summary}"),
            failed_job(13, f"FAIL: //pkg:target ()\n{summary}"),
            failed_job(14, "FAIL: //pkg:target (   )\nAssertionError: bad"),
            failed_job(15, f"FAIL: //pkg:target (Timed out) extra\n{summary}"),
            failed_job(16, f"ERROR: //pkg:target (Aborted)\n{summary}"),
            failed_job(17, f"ERROR: @repo//pkg:target (Aborted)\n{summary}"),
            failed_job(18, f"FAIL: @//pkg:target (Aborted)\n{summary}"),
            failed_job(19, f"FAIL: @@//pkg:target (Aborted)\n{summary}"),
            failed_job(20, f"FAIL: @@@repo//pkg:target (Aborted)\n{summary}"),
            failed_job(21, f"FAIL: @repo/sub//pkg:target (Aborted)\n{summary}"),
            failed_job(22, "FAIL: @repo//pkg: (Aborted)\nAssertionError: bad"),
            failed_job(23, "ERROR: test_add (example.Class)"),
        ],
    )
    report, _ = group_failures(evidence(run))
    assert [item.occurrence.job_id for item in report.ungrouped] == list(range(11, 24))
    assert all(item.reason == "insufficient_evidence" for item in report.ungrouped)
    assert sorted(
        [item.job_id for item in group.occurrences] for group in report.groups
    ) == [[1, 2], [3], [4], [5], [6], [7], [8], [9], [10]]
    by_first_job = {group.occurrences[0].job_id: group for group in report.groups}
    assert by_first_job[1].category == "timeout"
    assert by_first_job[10].category == "timeout"
    for job_id in (3, 4, 5, 6, 7, 8, 9):
        assert by_first_job[job_id].category == "test"


def test_bare_pytest_error_summaries_stay_ungrouped():
    run = workflow(
        100,
        [
            failed_job(1, "ERROR tests/test_cart.py::test_checkout"),
            failed_job(2, "ERROR [0.12s] tests/test_cart.py::test_checkout"),
            failed_job(
                3,
                "ERROR tests/test_cart.py::test_checkout - fixture 'db' not found",
            ),
        ],
    )
    report, _ = group_failures(evidence(run))
    assert [item.occurrence.job_id for item in report.ungrouped] == [1, 2]
    assert all(item.reason == "insufficient_evidence" for item in report.ungrouped)
    assert sorted(
        [item.job_id for item in group.occurrences] for group in report.groups
    ) == [[3]]


def test_grouping_distinguishes_parameters_with_spaces_and_delimiters():
    first = "tests/test_cli.py::test_arg[a - b]"
    second = "tests/test_cli.py::test_arg[a b]"
    jobs = [
        failed_job(i, f"FAILED {node} - AssertionError: bad")
        for i, node in enumerate((first, second, first), start=1)
    ]
    report, _ = group_failures(evidence(workflow(100, jobs)))
    assert report.ungrouped_occurrence_count == 0
    assert {
        group.occurrences[0].test_id: group.occurrence_count for group in report.groups
    } == {first: 2, second: 1}
