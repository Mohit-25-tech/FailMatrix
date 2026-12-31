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

import subprocess
from pathlib import Path

import pytest
from report_fixture import run_case

from failmatrix.github import GitHubError

SCRIPT = Path(__file__).resolve().parents[1] / ".github/scripts/action_report.py"
URL = "https://github.com/example/project/pull/42"


@pytest.fixture
def action_runner():
    namespace = {"__name__": "action_report"}
    exec(compile(SCRIPT.read_bytes(), str(SCRIPT), "exec"), namespace)
    return namespace


@pytest.mark.parametrize("status", ["complete_for_collected_runs", "incomplete"])
def test_markdown_report_and_status(action_runner, monkeypatch, tmp_path, status):
    import json

    data = json.loads(run_case()[0])
    data["summary"]["analysis_status"] = status

    def run(args, **kwargs):
        assert args[1:3] == ["-I", "-X"]
        assert args[-5:] == ["ingest", "--format", "json", "--", URL]
        assert kwargs["cwd"] != str(tmp_path)
        assert Path(kwargs["cwd"]).parent == tmp_path
        assert kwargs["env"]["GH_TOKEN"] == "fake-token"
        assert kwargs["timeout"] == 240
        return subprocess.CompletedProcess(args, 0, json.dumps(data).encode())

    outputs = tmp_path / "outputs"
    monkeypatch.setenv("GITHUB_OUTPUT", str(outputs))
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setenv("FAILMATRIX_URL", URL)
    monkeypatch.setenv("GH_TOKEN", "fake-token")
    monkeypatch.setattr(subprocess, "run", run)

    assert action_runner["main"]() == 0
    values = dict(line.split("=", 1) for line in outputs.read_text().splitlines())
    assert values["status"] == status
    report = Path(values["report-path"])
    assert report.parent.parent == tmp_path
    markdown = report.read_text(encoding="utf-8")
    assert markdown.startswith("# FailMatrix CI report")
    assert ("Analysis incomplete" in markdown) == (status == "incomplete")
    assert "fake-token" not in markdown


def test_rejects_untrusted_target_before_spawning_cli(action_runner, tmp_path):
    with pytest.raises(GitHubError):
        action_runner["generate_report"](URL + "\nstatus=forged", "token", tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_errors_do_not_log_child_diagnostics(
    action_runner, monkeypatch, tmp_path, capsys
):
    def fail(*args, **kwargs):
        raise subprocess.CalledProcessError(
            1, "cli", stderr=b"token\n::error::injected"
        )

    outputs = tmp_path / "outputs"
    monkeypatch.setenv("GITHUB_OUTPUT", str(outputs))
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setenv("FAILMATRIX_URL", URL)
    monkeypatch.setenv("GH_TOKEN", "token")
    monkeypatch.setattr(subprocess, "run", fail)

    assert action_runner["main"]() == 1
    assert outputs.read_text() == "report-path=\nstatus=error\n"
    err = capsys.readouterr().err
    assert "::error::" not in err
    assert "injected" not in err
    assert not list(tmp_path.glob("failmatrix-report-*"))
