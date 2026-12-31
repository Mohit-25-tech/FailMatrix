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
from importlib.metadata import version

import pytest
from typer.testing import CliRunner

from failmatrix import cli
from failmatrix.cli import app
from failmatrix.github import Attempt, Evidence, Job, Run

runner = CliRunner()


def test_help_lists_commands() -> None:
    result = runner.invoke(app, ["--help"])

    assert result.exit_code == 0
    assert "Show the installed FailMatrix version." in result.output
    assert "ingest" in result.output


def test_version_matches_installed_metadata() -> None:
    result = runner.invoke(app, ["version"])

    assert result.exit_code == 0
    assert result.output == f"failmatrix {version('failmatrix')}\n"


def test_analysis_command_is_unavailable() -> None:
    result = runner.invoke(app, ["analyze"])

    assert result.exit_code == 2
    assert "No such command" in result.output


def test_ingest_rejects_invalid_url_before_reading_credentials(monkeypatch) -> None:
    def unexpected():
        raise AssertionError("invalid input must not read credentials")

    monkeypatch.setattr(cli, "github_token", unexpected)
    result = runner.invoke(app, ["ingest", "https://other.example/org/repo/pull/1"])
    assert result.exit_code == 1
    assert "Expected an HTTPS github.com" in result.stderr


@pytest.mark.parametrize(
    "options",
    [["--json"], ["--format", "json"], ["--json", "--format", "json"]],
)
def test_ingest_json_is_machine_readable(monkeypatch, options) -> None:
    def collect(self, target):
        return Evidence(target, notes=["No associated workflow runs."])

    monkeypatch.setattr(cli.GitHubClient, "collect", collect)
    result = runner.invoke(
        app,
        ["ingest", "--anonymous", *options, "https://github.com/org/repo/pull/12"],
    )
    assert result.exit_code == 0
    assert json.loads(result.stdout)["target"]["number"] == 12
    assert json.loads(result.stdout)["notes"] == ["No associated workflow runs."]


@pytest.mark.parametrize(
    "options",
    [["--json", "--format", "markdown"], ["--format", "terminal", "--json"]],
)
def test_ingest_rejects_format_conflicts_before_io(monkeypatch, options) -> None:
    def unexpected(*args, **kwargs):
        raise AssertionError("conflicting formats must fail before any I/O")

    monkeypatch.setattr(cli, "github_token", unexpected)
    monkeypatch.setattr(cli.httpx, "Client", unexpected)
    result = runner.invoke(
        app, ["ingest", *options, "https://github.com/org/repo/pull/12"]
    )

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "--json" in result.stderr
    assert "--format" in result.stderr


def test_ingest_classifies_downloaded_logs_without_classifying_missing_logs(
    monkeypatch,
):
    def collect(self, target):
        log = "FAILED tests/test_cart.py::test_checkout - AssertionError: expected cart"
        sha = "1" * 40
        jobs = [
            Job({"id": 123}, "downloaded", log),
            Job(
                {"id": 124, "steps": [{"name": "Compile", "conclusion": "failure"}]},
                "unavailable",
            ),
            Job({"id": 125}, "downloaded", log),
        ]
        return Evidence(
            target,
            {"number": 12, "head": {"sha": sha}, "base": {"sha": "2" * 40}},
            [Run({"id": 1, "head_sha": sha}, [Attempt(1, {"head_sha": sha}, jobs)])],
        )

    monkeypatch.setattr(cli.GitHubClient, "collect", collect)
    args = ["ingest", "--anonymous", "https://github.com/org/repo/actions/runs/1"]
    result = runner.invoke(app, [*args, "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    first, second, _ = payload["runs"][0]["attempts"][0]["jobs"]
    assert first["classification"]["category"] == "test"
    assert first["classification"]["fingerprint"]
    assert second["classification"]["category"] is None
    assert second["classification"]["failed_step"] == "Compile"
    grouping = payload["grouping"]
    assert grouping["unique_failure_count"] == 1
    assert grouping["ungrouped_occurrence_count"] == 1
    (group,) = grouping["groups"]
    assert group["occurrence_count"] == 2
    assert [item["job_id"] for item in group["occurrences"]] == [123, 125]
    assert grouping["ungrouped"][0]["occurrence"]["job_id"] == 124
    assert payload["attribution"]["verdicts"][0]["verdict"] == "inconclusive"

    summary = runner.invoke(app, args)
    assert summary.exit_code == 0
    assert "Job 123: test (downloaded)" in summary.stdout
    assert "Job 124: insufficient evidence (unavailable)" in summary.stdout
    assert "3 occurrences, 1 unique supported failure, 1 ungrouped" in summary.stdout
    assert group["group_id"] in summary.stdout


@pytest.mark.parametrize(
    "options",
    [
        ["--omit-logs"],
        ["--format", "terminal", "--omit-logs"],
        ["--format", "markdown", "--omit-logs"],
    ],
)
def test_ingest_rejects_omit_logs_without_json_before_io(monkeypatch, options) -> None:
    def unexpected(*args, **kwargs):
        raise AssertionError("--omit-logs without JSON must fail before any I/O")

    monkeypatch.setattr(cli, "github_token", unexpected)
    monkeypatch.setattr(cli.httpx, "Client", unexpected)
    result = runner.invoke(
        app, ["ingest", *options, "https://github.com/org/repo/pull/12"]
    )
    assert result.exit_code == 1
    assert result.stdout == ""
    assert "--omit-logs" in result.stderr


@pytest.mark.parametrize(
    "options",
    [["--json", "--omit-logs"], ["--format", "json", "--omit-logs"]],
)
def test_ingest_omit_logs_drops_job_log_bodies_only(monkeypatch, options) -> None:
    def collect(self, target):
        log = "FAILED tests/test_cart.py::test_checkout - AssertionError: expected cart"
        sha = "1" * 40
        jobs = [
            Job({"id": 123}, "downloaded", log, "failed_step"),
            Job({"id": 124}, "unavailable"),
        ]
        return Evidence(
            target,
            {"number": 12, "head": {"sha": sha}, "base": {"sha": "2" * 40}},
            [Run({"id": 1, "head_sha": sha}, [Attempt(1, {"head_sha": sha}, jobs)])],
        )

    monkeypatch.setattr(cli.GitHubClient, "collect", collect)
    url = "https://github.com/org/repo/actions/runs/1"
    full = json.loads(
        runner.invoke(app, ["ingest", "--anonymous", "--json", url]).stdout
    )
    result = runner.invoke(app, ["ingest", "--anonymous", *options, url])
    assert result.exit_code == 0
    compact = json.loads(result.stdout)
    assert "log" in full["runs"][0]["attempts"][0]["jobs"][0]
    first, second = compact["runs"][0]["attempts"][0]["jobs"]
    assert "log" not in first and "log" not in second
    assert first["log_status"] == "downloaded"
    assert first["log_scope"] == "failed_step"
    assert second["log_status"] == "unavailable"
    assert compact["summary"] == full["summary"]
    assert compact["grouping"] == full["grouping"]
    assert compact["attribution"] == full["attribution"]
