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

"""Read bounded, explicitly trusted test-result manifests as data."""

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from failmatrix.history.junit import parse_junit
from failmatrix.history.models import HistoryError, _id
from failmatrix.security import Redactor

MAX_MANIFEST_BYTES = 1024 * 1024
MAX_TEST_RESULTS = 5000
OUTCOMES = ("passed", "failed", "skipped", "error")


@dataclass(frozen=True)
class TestManifest:
    repository_id: int
    workflow_id: int
    run_id: int
    attempt: int
    job_id: int
    head_sha: str
    step_number: int
    context_digest: str
    complete: bool
    results: tuple[tuple[str, str], ...]


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    for key, value in pairs:
        if key in fields:
            raise ValueError
        fields[key] = value
    return fields


def _hex(value: Any, size: int) -> bool:
    return (
        isinstance(value, str)
        and len(value) == size
        and all(char in "0123456789abcdef" for char in value)
    )


def _fields(value: Any, expected: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict) or value.keys() != expected:
        raise HistoryError("Unexpected fields in test result manifest.")
    return value


def _safe_text(value: Any, limit: int, redactors: list[Redactor]) -> str:
    if (
        not isinstance(value, str)
        or not 0 < len(value) <= limit
        or not value.isprintable()
        or value != value.strip()
        or any(redactor.text(value) != value for redactor in redactors)
    ):
        raise HistoryError("Manifest contains invalid or sensitive text.")
    return value


def _read_bounded(path: Path, label: str) -> bytes:
    try:
        if not path.is_file():
            raise OSError
        with path.open("rb") as stream:
            raw = stream.read(MAX_MANIFEST_BYTES + 1)
    except OSError:
        raise HistoryError(f"Could not open the local {label}.") from None
    if len(raw) > MAX_MANIFEST_BYTES:
        raise HistoryError(f"The {label} exceeds the byte limit.")
    return raw


def read_manifest(path: Path, *, junit: Path | None = None) -> TestManifest:
    try:
        raw = _read_bounded(path, "test result manifest")
        payload = json.loads(raw.decode("utf-8"), object_pairs_hook=_object)
    except (ValueError, RecursionError):
        raise HistoryError("Could not read a valid UTF-8 JSON test manifest.") from None

    id_keys = (
        "repository_id",
        "workflow_id",
        "run_id",
        "attempt",
        "job_id",
        "step_number",
    )
    data = _fields(
        payload,
        {
            *id_keys,
            "schema_version",
            "head_sha",
            "context",
            "complete",
            *({"results"} if junit is None else set()),
        },
    )
    if type(data["schema_version"]) is not int or data["schema_version"] != 1:
        raise HistoryError("Unsupported test manifest schema version.")
    identifiers = [_id(data[key]) for key in id_keys]
    if None in identifiers or not _hex(data["head_sha"], 40):
        raise HistoryError("Manifest has an invalid job identity or commit.")
    repo, workflow, run, attempt, job, step = identifiers
    assert repo and workflow and run and attempt and job and step
    complete = data["complete"]
    if type(complete) is not bool:
        raise HistoryError("Manifest completeness must be a boolean.")
    context = _fields(
        data["context"], {"runner_image", "toolchain", "dependency_digest", "selector"}
    )
    redactors = [
        Redactor(token)
        for name in ("GH_TOKEN", "GITHUB_TOKEN")
        if (token := os.getenv(name, "").strip())
    ] or [Redactor()]
    for key in ("runner_image", "toolchain", "selector"):
        _safe_text(context[key], 256, redactors)
    _safe_text(context["dependency_digest"], 64, redactors)
    if not _hex(context["dependency_digest"], 64):
        raise HistoryError("Manifest dependency digest must be a SHA-256 hex digest.")
    observations = (
        data["results"]
        if junit is None
        else parse_junit(
            _read_bounded(junit, "JUnit XML report"), max_results=MAX_TEST_RESULTS
        )
    )
    if (
        not isinstance(observations, list)
        or not 0 < len(observations) <= MAX_TEST_RESULTS
    ):
        raise HistoryError("Manifest must have between 1 and 5000 test results.")
    results: dict[str, str] = {}
    for result in observations:
        item = _fields(result, {"test_id", "outcome"})
        name = _safe_text(item["test_id"], 512, redactors)
        if "::" not in name or not all(name.split("::", 1)):
            raise HistoryError(
                "Manifest test IDs must include a module and exact test name."
            )
        outcome = item["outcome"]
        if outcome not in OUTCOMES:
            raise HistoryError("Manifest contains an unsupported test outcome.")
        results[name] = (
            outcome if results.get(name, outcome) == outcome else "ambiguous"
        )
    digest = hashlib.sha256(
        json.dumps(context, sort_keys=True, ensure_ascii=True).encode("ascii")
    ).hexdigest()
    return TestManifest(
        repo,
        workflow,
        run,
        attempt,
        job,
        data["head_sha"],
        step,
        digest,
        complete,
        tuple(sorted(results.items())),
    )
