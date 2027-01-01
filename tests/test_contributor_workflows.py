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
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"


@pytest.fixture
def workflow_run(tmp_path, monkeypatch):
    def run(file, pull_request, reads):
        workflow = yaml.safe_load((WORKFLOWS / file).read_text(encoding="utf-8"))
        (job,) = workflow["jobs"].values()
        (step,) = job["steps"]
        assert workflow["permissions"] == {}
        assert job["permissions"] == {"pull-requests": "write"}
        assert set(step["env"]) == {"GH_TOKEN"}
        event = tmp_path / "event.json"
        event.write_text(json.dumps({"pull_request": pull_request}), encoding="utf-8")
        monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
        monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
        reader, writer = Mock(side_effect=reads), Mock()
        monkeypatch.setattr("subprocess.check_output", reader)
        monkeypatch.setattr("subprocess.run", writer)
        try:
            exec(compile(step["run"], file, "exec"), {})
        except SystemExit as exit_:
            assert exit_.code == 0
        return reader, writer

    return run


@pytest.mark.parametrize(
    ("responses", "posts"),
    [
        (["false\n", "false\n"], 1),
        (["false\n", "false\ntrue\n"], 0),
        (["false\ntrue\n"], 0),
    ],
)
def test_welcome_checks_prior_prs_and_bot_marker(workflow_run, responses, posts):
    reader, writer = workflow_run(
        "pr-welcome.yml",
        {
            "number": 42,
            "author_association": "NONE",
            "user": {"login": "octocat", "type": "User"},
        },
        responses,
    )
    assert (
        ".pull_request != null and .number < 42" in reader.call_args_list[0].args[0][-1]
    )
    if len(responses) == 2:
        assert "github-actions[bot]" in reader.call_args.args[0][-1]
    assert writer.call_count == posts
    if posts:
        assert "Welcome @octocat" in writer.call_args.args[0][-1]


def test_welcome_skips_bots_and_invalid_logins(workflow_run):
    for user in ({"type": "Bot", "login": "robot"}, {"type": "User", "login": "x; y"}):
        reader, writer = workflow_run(
            "pr-welcome.yml",
            {"number": 42, "author_association": "NONE", "user": user},
            [],
        )
        reader.assert_not_called()
        writer.assert_not_called()


def test_pr_labeler_applies_existing_labels_only(workflow_run):
    files = [
        [{"filename": "tests/test_a.py"}, {"filename": ".github/workflows/ci.yml"}],
        [{"filename": "renamed.txt", "previous_filename": "docs/help.md"}],
    ]
    labels = [
        [{"name": "documentation"}, {"name": "area: ci", "archived_at": "2026-01-01"}]
    ]
    _, writer = workflow_run(
        "pr-labels.yml",
        {"number": 42, "labels": [{"name": "bug"}]},
        [json.dumps(files), json.dumps(labels)],
    )
    assert writer.call_args.args[0][-3:] == [
        "repos/owner/repo/issues/42/labels",
        "--input",
        "-",
    ]
    assert json.loads(writer.call_args.kwargs["input"]) == {"labels": ["documentation"]}


@pytest.mark.parametrize(
    "file",
    [
        {"filename": ".github/workflows/ci.yml"},
        {"filename": ".github/scripts/check_docs.py"},
        {
            "filename": "check_docs.py",
            "previous_filename": ".github/scripts/check_docs.py",
        },
    ],
)
def test_pr_labeler_applies_ci_label(workflow_run, file):
    _, writer = workflow_run(
        "pr-labels.yml",
        {"number": 42, "labels": []},
        [json.dumps([[file]]), json.dumps([[{"name": "area: ci"}]])],
    )
    assert json.loads(writer.call_args.kwargs["input"]) == {"labels": ["area: ci"]}
