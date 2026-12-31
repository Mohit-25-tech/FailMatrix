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

"""End-to-end checks for the installed CLI and release benchmark."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from report_fixture import rerun_report, run_case

from failmatrix.reporting import render_text


def test_direct_failed_attempt_keeps_latest_passing_run_result():
    report = rerun_report("success", "/attempts/1")
    assert [a["number"] for a in report["runs"][0]["attempts"]] == [1]
    assert report["summary"]["failed_attempt_count"] == 1
    assert report["summary"]["failed_run_count"] == 0
    assert report["summary"]["failed_runs_without_checks"] == 0


def test_earlier_failed_checks_do_not_cover_a_rerun_without_jobs():
    summary = rerun_report("startup_failure")["summary"]
    assert summary["failed_check_count"] == 1
    assert summary["failed_attempt_count"] == 2
    assert summary["failed_run_count"] == 1
    assert summary["failed_runs_without_checks"] == 1
    assert summary["workflow_failures_without_jobs"][0]["attempt"] == 2
    assert summary["analysis_status"] == "incomplete"


def test_direct_link_does_not_infer_missing_checks_for_an_uncollected_attempt():
    report = rerun_report("failure", "/attempts/1")
    summary = report["summary"]
    assert [a["number"] for a in report["runs"][0]["attempts"]] == [1]
    assert summary["failed_run_count"] == 1
    assert summary["failed_attempt_count"] == 1
    assert summary["failed_check_count"] == 1
    assert summary["failed_runs_without_checks"] == 0
    assert summary["workflow_failures_without_jobs"] == []
    assert summary["analysis_status"] == "incomplete"
    for markdown in (False, True):
        text = render_text(report, markdown=markdown)
        assert "Runs whose latest attempt failed: 1 of 1." in text
        assert "Latest run failures without recorded failed checks" not in text


def test_direct_link_to_the_latest_failed_attempt_reports_its_missing_checks():
    report = rerun_report("failure", "/attempts/2")
    summary = report["summary"]
    assert summary["failed_runs_without_checks"] == 1
    assert summary["workflow_failures_without_jobs"][0]["attempt"] == 2
    for markdown in (False, True):
        assert "Latest run failures without recorded failed checks: 1." in render_text(
            report, markdown=markdown
        )


def test_report_benchmark_runs_without_the_test_tree(tmp_path):
    scripts = tmp_path / "benchmarks"
    shutil.copytree(
        Path(__file__).resolve().parents[1] / "benchmarks",
        scripts,
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    result = subprocess.run(
        [sys.executable, "benchmarks/benchmark_report.py", "--iterations", "1"],
        cwd=tmp_path,
        env={key: value for key, value in os.environ.items() if key != "PYTHONPATH"},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    rows = [
        [cell.strip() for cell in line.split("|")[:3]]
        for line in result.stdout.splitlines()
        if "failed jobs" in line
    ]
    assert rows == [
        ["4 failed jobs", "json", "24 HTTP requests"],
        ["4 failed jobs", "markdown", "24 HTTP requests"],
        ["40 failed jobs", "json", "132 HTTP requests"],
        ["40 failed jobs", "markdown", "132 HTTP requests"],
    ]


def test_pr_ingestion_to_structured_attribution_report():
    output, requests = run_case()
    payload = json.loads(output)
    assert requests == 24
    assert payload["summary"]["failed_check_count"] == 4
    assert payload["summary"]["log_status_counts"] == {"downloaded": 4}
    groups = payload["grouping"]["groups"]
    assert {group["category"] for group in groups} == {"test"}
    assert len(groups) == 2
    assert all(group["occurrence_count"] == 2 for group in groups)
    verdicts = {item["verdict"]: item for item in payload["attribution"]["verdicts"]}
    assert verdicts.keys() == {
        "suspected PR regression",
        "observed pre-existing failure",
    }
    ref = verdicts["observed pre-existing failure"]["baselines"][0]
    assert ref["excerpt"] == "AssertionError: expected value"
    assert ref["url"].startswith("https://github.com/example/project/actions/runs/")
    assert "[redacted]" in payload["runs"][0]["attempts"][0]["jobs"][0]["log"]


def test_pr_ingestion_to_markdown_and_terminal_reports():
    terminal, _ = run_case(output_format="terminal")
    markdown, _ = run_case(output_format="markdown")
    for output in (terminal, markdown):
        assert "Failed checks observed: 4" in output
        assert "observed pre-existing failure" in output
        assert "suspected PR regression" in output
        assert "Next step" in output
    assert markdown.startswith("# FailMatrix CI report")
    assert "[Baseline](https://github.com/example/project/actions/runs/" in markdown
