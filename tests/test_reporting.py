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
from copy import deepcopy

import pytest
from typer.testing import CliRunner

from failmatrix import cli
from failmatrix.attribution import Attribution, Reference, Verdict
from failmatrix.github import Attempt, Evidence, Job, Run, parse_target
from failmatrix.grouping import group_failures
from failmatrix.reporting import build_report, render_text
from failmatrix.security import Redactor

SHA = "1" * 40
BASE = "2" * 40
URL = "https://github.com/org/repo/actions/runs/10"
TOKEN = "example-opaque-token"


def fixture(monkeypatch, *, flaky=False):
    def collect(self, target):
        metadata = {
            "id": 10,
            "head_sha": SHA,
            "status": "completed",
            "conclusion": "failure",
        }
        good = Job(
            {
                "id": 11,
                "name": "\x1b[31m[click](https://evil.test)\x1b[0m\u202e <img src=x>",
            },
            "downloaded",
            "FAILED tests/test_cart.py::test_item - AssertionError: expected stock",
        )
        attempts = [Attempt(1, metadata, [good])]
        notes = []
        if flaky:
            metadata = {**metadata, "conclusion": "success", "run_attempt": 2}
            passed = Job({"id": 13, "status": "completed", "conclusion": "success"})
            attempts.append(Attempt(2, metadata, [passed]))
        else:
            missing = Job(
                {
                    "id": 12,
                    "html_url": "javascript:alert(1)",
                    "api_key": "unsafe-value",
                },
                "unavailable",
            )
            attempts[0].jobs.append(missing)
            notes.append(f"Job 12 logs unavailable. Protected credential: {TOKEN}")
        return Evidence(
            target,
            {"number": 3, "head": {"sha": SHA}, "base": {"sha": BASE, "ref": "main"}},
            [Run(metadata, attempts)],
            notes,
        )

    def attribute(evidence, grouping, github):
        reference = Reference(
            9,
            1,
            19,
            42,
            BASE,
            "https://github.com/org/repo/actions/runs/9/job/19",
            "matching_baseline_failure",
            excerpt=f"Evidence contained {TOKEN}",
        )
        if flaky:
            rerun = Reference(
                10,
                2,
                13,
                42,
                SHA,
                "https://github.com/org/repo/actions/runs/10/job/13",
                "passing_pr_rerun",
            )
            verdict = Verdict(
                grouping.groups[0].group_id,
                "possible flaky behavior",
                ["Comparable attempts produced different outcomes."],
                [],
                [rerun],
            )
            return Attribution(
                BASE, "main", [verdict], grouping.ungrouped_occurrence_count
            )
        verdict = Verdict(
            grouping.groups[0].group_id,
            "observed pre-existing failure",
            ["A comparable baseline reproduced the failure."],
            [reference],
            [],
        )
        return Attribution(BASE, "main", [verdict], grouping.ungrouped_occurrence_count)

    monkeypatch.setattr(cli.GitHubClient, "collect", collect)
    monkeypatch.setattr(cli, "attribute_failures", attribute)
    monkeypatch.setattr(cli, "github_token", lambda: TOKEN)


def test_terminal_report_explains_incomplete_analysis_and_next_steps(monkeypatch):
    fixture(monkeypatch)
    result = CliRunner().invoke(cli.app, ["ingest", URL])
    assert result.exit_code == 0
    assert "Failed checks observed: 2 job attempts" in result.stdout
    assert "Analysis incomplete" in result.stdout
    assert "Logs unavailable: 1" in result.stdout
    assert "observed pre-existing failure" in result.stdout
    assert "https://github.com/org/repo/actions/runs/9/job/19" in result.stdout
    assert "Review the linked base failure" in result.stdout
    assert "source https://github.com/org/repo/actions/runs/10/job/11" in result.stdout
    assert "· source ·" not in result.stdout
    assert "Job 12 logs unavailable" in result.stderr
    assert TOKEN not in result.output
    assert "\x1b" not in result.output and "\u202e" not in result.output


def test_markdown_escapes_untrusted_content_and_keeps_github_links(monkeypatch):
    fixture(monkeypatch)
    result = CliRunner().invoke(cli.app, ["ingest", "--format", "markdown", URL])
    assert result.exit_code == 0
    assert result.stderr == ""
    assert result.stdout.startswith("# FailMatrix CI report")
    assert (
        "[Job 11](https://github.com/org/repo/actions/runs/10/job/11)" in result.stdout
    )
    assert (
        "[Baseline](https://github.com/org/repo/actions/runs/9/job/19)" in result.stdout
    )
    assert "[click](https://evil.test)" not in result.stdout
    assert "javascript:" not in result.stdout
    assert "&lt;img src=x&gt;" in result.stdout
    assert "## Collection notes" in result.stdout
    assert TOKEN not in result.stdout


def _report_for(evidence):
    grouping, classifications = group_failures(evidence)
    attribution = Attribution(None, None, [], grouping.ungrouped_occurrence_count)
    return build_report(evidence, grouping, classifications, attribution, Redactor())


@pytest.mark.parametrize("markdown", [False, True])
def test_reports_additional_diagnoses_with_truncated_evidence(markdown):
    metadata = {
        "id": 10,
        "head_sha": SHA,
        "status": "completed",
        "conclusion": "failure",
    }
    job = Job(
        {"id": 11, "status": "completed", "conclusion": "failure"},
        "truncated",
        "FAILED tests/test_csv.py::test_quotes - AssertionError: expected string\n"
        "FAILED tests/test_sparse.py::test_slice - NotImplementedError: bad slice\n",
        "failed_step",
    )
    report = _report_for(
        Evidence(parse_target(URL), runs=[Run(metadata, [Attempt(1, metadata, [job])])])
    )
    encoded = json.loads(json.dumps(report))
    result = encoded["runs"][0]["attempts"][0]["jobs"][0]["classification"]
    assert (
        result["additional_diagnoses"][0]["test_id"]
        == "tests/test_sparse.py::test_slice"
    )
    assert encoded["summary"]["failed_check_count"] == 1
    assert encoded["summary"]["analysis_status"] == "incomplete"
    text = render_text(encoded, markdown=markdown)
    assert "Additional job diagnoses" in text
    assert "[truncated, failed step only]" in text
    assert "NotImplementedError: bad slice" in text.replace("\\:", ":")


@pytest.mark.parametrize("with_jobs", [False, True])
def test_action_required_is_incomplete_without_counting_as_failure(with_jobs):
    gate = {"id": 10, "status": "completed", "conclusion": "action_required"}
    jobs = (
        [Job({"id": 11, "status": "completed", "conclusion": "action_required"})]
        if with_jobs
        else []
    )
    failure = {"id": 20, "status": "completed", "conclusion": "startup_failure"}
    evidence = Evidence(
        parse_target(URL),
        runs=[
            Run(gate, [Attempt(1, gate, jobs)]),
            Run(failure, [Attempt(1, failure, [])]),
        ],
    )
    report = _report_for(evidence)
    summary = report["summary"]
    assert summary["attempt_count"] == 2
    assert summary["failed_attempt_count"] == summary["failed_run_count"] == 1
    assert summary["failed_runs_without_checks"] == 1
    assert summary["failed_check_count"] == 0
    assert summary["analysis_status"] == "incomplete"
    assert (
        report["runs"][0]["attempts"][0]["metadata"]["conclusion"] == "action_required"
    )
    assert "approval or policy blocks" in render_text(report)
    if not with_jobs:
        assert "action required. No jobs listed." in render_text(report)


def test_empty_pr_separates_markdown_notes_from_next_steps():
    evidence = Evidence(
        parse_target("https://github.com/org/repo/pull/3"),
        {"number": 3, "head": {"sha": SHA}, "base": {"sha": BASE}},
        notes=["No associated workflow runs were found for the current PR."],
    )
    rendered = render_text(_report_for(evidence), markdown=True)
    assert (
        "## Collection notes\n\n"
        "- No associated workflow runs were found for the current PR.\n\n"
        "Next step: Review collection notes"
    ) in rendered


@pytest.mark.parametrize("markdown", [False, True])
@pytest.mark.parametrize("with_logs", [False, True])
def test_jobless_failure_separates_bullets_from_summary(markdown, with_logs):
    metadata = {"id": 10, "head_sha": SHA, "conclusion": "failure"}
    runs = [Run(metadata, [Attempt(1, metadata, [])])]
    if with_logs:
        job = Job(
            {"id": 11, "name": "test", "conclusion": "failure"},
            "downloaded",
            "FAILED tests/test_cart.py::test_item - AssertionError: expected stock",
        )
        other = {**metadata, "id": 20}
        runs.append(Run(other, [Attempt(1, other, [job])]))
    evidence = Evidence(
        parse_target("https://github.com/org/repo/pull/3"),
        runs=runs,
        notes=["Run 10 attempt 1: GitHub reports failure and listed no jobs."],
    )
    rendered = render_text(_report_for(evidence), markdown=markdown)
    following = "Logs downloaded: 1" if with_logs else "Failure grouping:"
    assert f"No jobs listed.\n\n{following}" in rendered
    if markdown:
        assert "and listed no jobs.\n\nNext step: Review collection notes" in rendered


def test_repeated_reports_redact_private_copies_without_changing_inputs():
    steps = [{"name": f"Run {TOKEN}", "api_key": "unsafe-value"}]
    job = Job({"id": 11, "steps": steps, "labels": (TOKEN,)}, "unavailable")
    metadata = {"id": 10, "head_sha": SHA, "conclusion": "failure"}
    run = Run(metadata, [Attempt(1, metadata, [job])])
    evidence = Evidence(parse_target(URL), runs=[run], notes=[TOKEN])
    grouping, classifications = group_failures(evidence)
    attribution = Attribution(None, None, [], grouping.ungrouped_occurrence_count)
    inputs = (evidence, grouping, classifications, attribution)
    original = deepcopy(inputs)

    report = build_report(*inputs, Redactor(TOKEN))
    again = build_report(*inputs, Redactor(TOKEN))
    assert json.dumps(report) == json.dumps(again)
    assert report["notes"] == ["[redacted]"]
    result = report["runs"][0]["attempts"][0]["jobs"][0]["metadata"]
    assert result["steps"] == [{"name": "Run [redacted]", "api_key": "[redacted]"}]
    assert result["labels"] == ["[redacted]"]
    result["steps"].clear()
    assert inputs == original
    assert report != again


def test_json_formats_preserve_schema_and_redact_all_nested_evidence(monkeypatch):
    fixture(monkeypatch)
    legacy = CliRunner().invoke(cli.app, ["ingest", "--json", URL])
    explicit = CliRunner().invoke(cli.app, ["ingest", "--format", "json", URL])
    assert legacy.exit_code == explicit.exit_code == 0
    for value in [TOKEN, "unsafe-value", "\\u001b", "\\u202e"]:
        assert value not in legacy.stdout
    report = json.loads(legacy.stdout)
    assert report == json.loads(explicit.stdout)
    assert report["summary"]["failed_check_count"] == 2
    assert report["summary"]["failed_attempt_count"] == 1
    assert report["summary"]["failed_run_count"] == 1
    assert report["summary"]["failed_runs_without_checks"] == 0
    assert report["summary"]["analysis_status"] == "incomplete"
    assert report["grouping"]["unique_failure_count"] == 1
    verdict = report["attribution"]["verdicts"][0]
    assert verdict["recommended_next_step"].startswith("Review")
    assert verdict["baselines"][0]["excerpt"] == "Evidence contained [redacted]"
    assert report["runs"][0]["attempts"][0]["jobs"][0]["classification"]["fingerprint"]


@pytest.mark.parametrize("markdown", [False, True])
def test_failed_step_scope_is_local_to_the_job(monkeypatch, markdown):
    fixture(monkeypatch)
    result = CliRunner().invoke(cli.app, ["ingest", "--json", URL])
    assert result.exit_code == 0
    report = json.loads(result.stdout)
    job = report["runs"][0]["attempts"][0]["jobs"][0]
    assert job["log_scope"] == "job"
    full = render_text(report, markdown=markdown)
    assert "(downloaded)" in full
    assert "failed step only" not in full

    job["log_scope"] = "failed_step"
    original = deepcopy(report)
    text = render_text(report, markdown=markdown)
    line = next(line for line in text.splitlines() if "Job 11" in line)
    assert "(downloaded, failed step only)" in line
    assert f"{URL}/job/11" in line
    assert text.count("failed step only") == 1
    assert report == original


def test_invalid_format_does_not_echo_input():
    result = CliRunner().invoke(cli.app, ["ingest", "--format", TOKEN, URL])
    assert result.exit_code == 1
    assert TOKEN not in result.output


@pytest.mark.parametrize("format_name", ["terminal", "markdown"])
def test_passing_rerun_keeps_failed_attempt_in_summary(monkeypatch, format_name):
    fixture(monkeypatch, flaky=True)
    result = CliRunner().invoke(cli.app, ["ingest", "--format", format_name, URL])
    assert result.exit_code == 0
    assert "Failed checks observed: 1 job attempt." in result.stdout
    assert "Failed workflow attempts: 1 of 2 collected." in result.stdout
    assert "Runs whose latest attempt failed: 0 of 1." in result.stdout
    assert "Attribution: possible flaky behavior" in result.stdout


def test_passing_rerun_preserves_both_attempts_and_latest_run_count(monkeypatch):
    fixture(monkeypatch, flaky=True)
    result = CliRunner().invoke(cli.app, ["ingest", "--json", URL])
    assert result.exit_code == 0
    report = json.loads(result.stdout)
    summary = report["summary"]
    assert summary["failed_check_count"] == 1
    assert summary["failed_attempt_count"] == 1
    assert summary["failed_run_count"] == 0
    first, latest = report["runs"][0]["attempts"]
    assert (first["number"], first["metadata"]["conclusion"]) == (1, "failure")
    assert (latest["number"], latest["metadata"]["conclusion"]) == (2, "success")
    verdict = report["attribution"]["verdicts"][0]
    assert verdict["verdict"] == "possible flaky behavior"
    assert verdict["pr_reruns"][0]["job_id"] == 13


def test_flaky_next_step_compares_attempts_and_logs(monkeypatch):
    fixture(monkeypatch, flaky=True)
    result = CliRunner().invoke(cli.app, ["ingest", "--format", "markdown", URL])
    assert result.exit_code == 0
    assert "Attribution: possible flaky behavior" in result.stdout
    assert (
        "[Job 11](https://github.com/org/repo/actions/runs/10/job/11)" in result.stdout
    )
    assert (
        "[PR rerun](https://github.com/org/repo/actions/runs/10/job/13)"
        in result.stdout
    )
    assert "Next step: Compare linked attempts and their logs." in result.stdout


@pytest.mark.parametrize("markdown", [False, True])
@pytest.mark.parametrize(
    ("count", "suffix", "group_sizes"), [(0, "s", ()), (1, "", (1,)), (2, "s", (1, 2))]
)
def test_report_count_grammar(count, suffix, group_sizes, markdown):
    report = {
        "summary": {
            "run_count": count,
            "attempt_count": count,
            "job_count": count,
            "failed_check_count": count,
            "failed_attempt_count": count,
            "failed_run_count": count,
            "analysis_status": "complete_for_collected_runs",
            "failed_runs_without_checks": 0,
            "workflow_failures_without_jobs": [],
            "log_status_counts": {},
            "recommended_next_steps": [],
        },
        "pull_request": None,
        "grouping": {
            "occurrence_count": sum(group_sizes),
            "unique_failure_count": count,
            "ungrouped_occurrence_count": 0,
            "groups": [
                {
                    "group_id": f"F{i}",
                    "category": "test",
                    "occurrence_count": group_size,
                    "occurrences": [],
                }
                for i, group_size in enumerate(group_sizes)
            ],
            "ungrouped": [],
        },
        "attribution": {"verdicts": []},
        "notes": [],
    }
    rendered = render_text(report, markdown=markdown)
    assert (
        f"Collected {count} run{suffix}, {count} attempt{suffix}, {count} job{suffix}."
        in rendered
    )
    assert f"Failed checks observed: {count} job attempt{suffix}." in rendered
    assert f"Failed workflow attempts: {count} of {count} collected." in rendered
    assert f"Runs whose latest attempt failed: {count} of {count}." in rendered
    assert (
        f"Failure grouping: {sum(group_sizes)} occurrence{suffix}, "
        f"{count} unique supported failure{suffix}, 0 ungrouped." in rendered
    )
    if count:
        heading = "## F0  test  1 occurrence" if markdown else "F0  test  1 occurrence"
        assert heading in rendered.splitlines()
    if count == 2:
        heading = (
            "## F1  test  2 occurrences" if markdown else "F1  test  2 occurrences"
        )
        assert heading in rendered.splitlines()


@pytest.mark.parametrize("verdict_name", ["inconclusive", "suspected PR regression"])
def test_aborted_test_without_trace_points_to_job_log(verdict_name):
    log = (
        "FAIL: //tests/pallas:pallas_shape_poly_test_tpu (Aborted)\n"
        "INFO: Build completed, 1 test FAILED, 24240 total actions\n"
    )
    metadata = {"id": 1, "head_sha": SHA, "workflow_id": 1, "name": "Bazel"}
    job = Job(
        {"id": 10, "name": "t", "status": "completed", "conclusion": "failure"},
        "downloaded",
        log,
    )
    evidence = Evidence(
        parse_target("https://github.com/o/r/actions/runs/1"),
        None,
        [Run(metadata, [Attempt(1, {**metadata, "conclusion": "failure"}, [job])])],
    )
    grouping, classifications = group_failures(evidence)
    verdict = Verdict(grouping.groups[0].group_id, verdict_name, ["reason"], [], [])
    report = build_report(
        evidence,
        grouping,
        classifications,
        Attribution(None, None, [verdict], 0),
        Redactor(),
    )
    step = report["attribution"]["verdicts"][0]["recommended_next_step"]
    assert "Inspect the failed test output in the linked job log" in step
    assert "source frame" not in step
    assert "reproduce the assertion" not in step


@pytest.mark.parametrize(
    "log",
    [
        "FAILED tests/test_cart.py::test_item - AssertionError: expected stock\n",
        (
            "____ test_item ____\n"
            "tests/test_cart.py:12: in test_item\n"
            "    check()\n"
            "E   RuntimeError: boom\n"
            "FAILED tests/test_cart.py::test_item - RuntimeError: boom\n"
        ),
    ],
)
def test_test_failure_with_assertion_or_trace_keeps_source_frame_advice(log):
    metadata = {"id": 1, "head_sha": SHA, "workflow_id": 1, "name": "pytest"}
    job = Job(
        {"id": 10, "name": "t", "status": "completed", "conclusion": "failure"},
        "downloaded",
        log,
    )
    evidence = Evidence(
        parse_target("https://github.com/o/r/actions/runs/1"),
        None,
        [Run(metadata, [Attempt(1, {**metadata, "conclusion": "failure"}, [job])])],
    )
    grouping, classifications = group_failures(evidence)
    assert grouping.groups[0].category == "test"
    verdict = Verdict(grouping.groups[0].group_id, "inconclusive", ["reason"], [], [])
    report = build_report(
        evidence,
        grouping,
        classifications,
        Attribution(None, None, [verdict], 0),
        Redactor(),
    )
    step = report["attribution"]["verdicts"][0]["recommended_next_step"]
    assert (
        "Open the failed test and source frame to reproduce the assertion locally."
        in step
    )


def test_compact_json_omits_log_bodies_while_retaining_findings_and_redaction(
    monkeypatch,
):
    fixture(monkeypatch)
    full = CliRunner().invoke(cli.app, ["ingest", "--json", URL])
    compact = CliRunner().invoke(cli.app, ["ingest", "--json", "--omit-logs", URL])
    assert full.exit_code == 0 and compact.exit_code == 0
    assert len(compact.stdout) < len(full.stdout)
    full_data = json.loads(full.stdout)
    compact_data = json.loads(compact.stdout)
    assert TOKEN not in compact.stdout
    assert "unsafe-value" not in compact.stdout
    jobs = compact_data["runs"][0]["attempts"][0]["jobs"]
    job_name = jobs[0]["metadata"]["name"]
    assert "\x1b" not in job_name and "\u202e" not in job_name
    assert compact_data["summary"] == full_data["summary"]
    assert compact_data["grouping"] == full_data["grouping"]
    assert compact_data["attribution"] == full_data["attribution"]
    assert compact_data["notes"] == full_data["notes"]
    assert all("log" not in job for job in jobs)
    assert [job["log_status"] for job in jobs] == ["downloaded", "unavailable"]
    assert [job["log_scope"] for job in jobs] == ["job", "job"]
    assert (
        jobs[0]["classification"]
        == (full_data["runs"][0]["attempts"][0]["jobs"][0]["classification"])
    )


def test_build_report_include_logs_false_preserves_caps_and_shrinks_payload():
    metadata = {
        "id": 10,
        "head_sha": SHA,
        "status": "completed",
        "conclusion": "failure",
    }
    big_log = (
        f"secret={TOKEN}\n"
        + ("info line\n" * 500)
        + "FAILED tests/test_csv.py::test_quotes - AssertionError: expected string\n"
        + "FAILED tests/test_sparse.py::test_slice - NotImplementedError: bad slice\n"
    )
    jobs = [
        Job(
            {"id": 11, "status": "completed", "conclusion": "failure"},
            "truncated",
            big_log,
            "failed_step",
        ),
        Job(
            {"id": 12, "status": "completed", "conclusion": "failure"},
            "budget_exhausted",
        ),
    ]
    evidence = Evidence(
        parse_target(URL),
        runs=[Run(metadata, [Attempt(1, metadata, jobs)])],
        notes=[f"Budget cap reached with {TOKEN}"],
    )
    grouping, classifications = group_failures(evidence)
    attribution = Attribution(None, None, [], grouping.ungrouped_occurrence_count)
    full = build_report(
        evidence, grouping, classifications, attribution, Redactor(TOKEN)
    )
    compact = build_report(
        evidence,
        grouping,
        classifications,
        attribution,
        Redactor(TOKEN),
        include_logs=False,
    )
    full_json = json.dumps(full, ensure_ascii=True)
    compact_json = json.dumps(compact, ensure_ascii=True)
    assert len(compact_json) < len(full_json)
    assert TOKEN not in compact_json
    assert "info line" not in compact_json
    assert compact["summary"] == full["summary"]
    assert compact["summary"]["log_status_counts"] == {
        "budget_exhausted": 1,
        "truncated": 1,
    }
    assert compact["grouping"] == full["grouping"]
    assert compact["attribution"] == full["attribution"]
    compact_jobs = compact["runs"][0]["attempts"][0]["jobs"]
    assert all("log" not in job for job in compact_jobs)
    assert compact_jobs[0]["log_scope"] == "failed_step"
    assert compact_jobs[0]["log_status"] == "truncated"
    assert compact_jobs[0]["classification"]["additional_diagnoses"]
    assert compact_jobs[1]["log_status"] == "budget_exhausted"
