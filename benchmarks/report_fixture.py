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

"""Shared deterministic PR-to-report cases for tests and release benchmarks."""

import base64
import hashlib
import json
import os
from unittest.mock import patch

import httpx
from typer.testing import CliRunner

from failmatrix.cli import app

PR_URL = "https://github.com/example/project/pull/42"
ROOT = "/repos/example/project"
HEAD, BASE, MERGE = ("1" * 40, "2" * 40, "3" * 40)
TOKEN = "ghp_synthetic_example_not_a_credential"
LOG_SECRET = "synthetic-password-value"


def _run(run_id, sha, workflow, event):
    return {
        "id": run_id,
        "head_sha": sha,
        "head_branch": "main" if event == "push" else "feature",
        "event": event,
        "status": "completed",
        "conclusion": "failure",
        "run_attempt": 1,
        "workflow_id": workflow,
        "name": f"Workflow {workflow}",
        "path": f".github/workflows/workflow-{workflow}.yml",
        "pull_requests": []
        if event == "push"
        else [
            {
                "number": 42,
                "head": {"sha": HEAD},
                "base": {"sha": BASE},
            }
        ],
    }


def _job(run_id, index):
    baseline = run_id >= 20
    status = "success" if baseline and index % 2 == 0 else "failure"
    return {
        "id": run_id * 1000 + index,
        "name": f"tests (case {index}, Python 3.11)",
        "labels": ["ubuntu-latest"],
        "status": "completed",
        "conclusion": status,
        "started_at": "2026-01-01T08:00:00Z" if baseline else "2026-01-01T12:00:00Z",
        "completed_at": "2026-01-01T09:00:00Z" if baseline else "2026-01-01T13:00:00Z",
        "steps": [{"number": 1, "name": "Run tests", "conclusion": status}],
    }


def _ingest(handler, *args):
    client = httpx.Client(transport=httpx.MockTransport(handler))
    with (
        patch("failmatrix.cli.httpx.Client", return_value=client),
        patch.dict(os.environ, {"GH_TOKEN": TOKEN}),
    ):
        result = CliRunner().invoke(app, ["ingest", *args])
    if result.exception is not None:
        raise result.exception
    if result.exit_code != 0:
        raise RuntimeError(f"Fixture CLI exited with code {result.exit_code}")
    if any(
        value in result.output for value in (TOKEN, LOG_SECRET, "sig=fixture", "\x1b")
    ):
        raise AssertionError(
            "Unexpected credential or escape sequence in fixture output"
        )
    return result.stdout


def workflow_payload(text="jobs: {tests: {runs-on: ubuntu-latest}}"):
    raw = text.encode()
    header = f"blob {len(raw)}\0".encode("ascii")
    return {
        "type": "file",
        "sha": hashlib.sha1(header + raw, usedforsecurity=False).hexdigest(),
        "encoding": "base64",
        "content": base64.b64encode(raw).decode("ascii"),
    }


def run_case(jobs_per_workflow=2, output_format="json"):
    """Run the CLI in process with synthetic HTTP responses."""
    requests = 0

    def handler(request):
        nonlocal requests
        requests += 1
        assert request.method == "GET"
        path = request.url.path
        if request.url.host == "release-fixtures.blob.core.windows.net":
            assert "authorization" not in request.headers
            assert "cookie" not in request.headers
            index = int(path.rsplit("/", 1)[-1])
            case = "checkout" if index % 2 == 0 else "export"
            log = (
                "\x1b[32m##[group]Run pytest\x1b[0m\n"
                f"FAILED tests/test_cart.py::test_{case} - "
                "AssertionError: expected value\n"
                f"Authorization: Bearer {TOKEN}\nPASSWORD={LOG_SECRET}\n"
            )
            return httpx.Response(200, text=log)

        assert request.url.host == "api.github.com"
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        if path == f"{ROOT}/pulls/42":
            return httpx.Response(
                200,
                json={
                    "number": 42,
                    "head": {"sha": HEAD},
                    "base": {"sha": BASE, "ref": "main"},
                    "merge_commit_sha": MERGE,
                },
            )
        if path == f"{ROOT}/actions/runs":
            sha = request.url.params["head_sha"]
            if sha == BASE:
                assert request.url.params["branch"] == "main"
                items = [_run(20, BASE, 1, "push"), _run(21, BASE, 2, "push")]
            elif sha == HEAD:
                items = [
                    _run(10, HEAD, 1, "pull_request"),
                    _run(11, HEAD, 2, "pull_request"),
                ]
            else:
                assert sha == MERGE
                items = []
            return httpx.Response(
                200, json={"workflow_runs": items, "total_count": len(items)}
            )
        if path.startswith(f"{ROOT}/contents/"):
            assert request.url.params["ref"] in {BASE, MERGE}
            return httpx.Response(200, json=workflow_payload())
        if path.endswith("/attempts/1/jobs"):
            run_id = int(path.split("/")[-4])
            jobs = [_job(run_id, index) for index in range(jobs_per_workflow)]
            return httpx.Response(200, json={"jobs": jobs, "total_count": len(jobs)})
        if path.endswith("/logs"):
            job_id = int(path.split("/")[-2])
            return httpx.Response(
                302,
                headers={
                    "Location": f"https://release-fixtures.blob.core.windows.net/{job_id}?sig=fixture"
                },
            )
        raise AssertionError(f"Unexpected fixture path: {path}")

    return _ingest(handler, "--format", output_format, PR_URL), requests


def rerun_report(latest_conclusion, suffix=""):
    run_path = f"{ROOT}/actions/runs/10"
    first = _run(10, HEAD, 1, "push")
    responses = {
        run_path: {**first, "run_attempt": 2, "conclusion": latest_conclusion},
        f"{run_path}/attempts/1": first,
        f"{run_path}/attempts/1/jobs": {"jobs": [_job(10, 0)]},
        f"{run_path}/attempts/2/jobs": {"jobs": []},
    }

    def handler(request):
        if request.url.path == f"{ROOT}/actions/jobs/10000/logs":
            return httpx.Response(200, content=b"FAILED test_cart.py - AssertionError")
        return httpx.Response(200, json=responses[request.url.path])

    url = "https://github.com/example/project/actions/runs/10" + suffix
    return json.loads(_ingest(handler, "--json", url))
