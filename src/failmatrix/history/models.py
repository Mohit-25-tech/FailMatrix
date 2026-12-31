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

"""Project collected evidence into bounded, sanitized history records."""

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from failmatrix.classification import Classification, Diagnosis
from failmatrix.github import Evidence, is_int
from failmatrix.grouping import JobKey, _supported
from failmatrix.security import REDACTED, Redactor

# Bump when persisted fingerprint semantics change. Queries never combine versions.
FINGERPRINT_VERSION = 1
_SHA = re.compile(r"[0-9a-f]{40}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_SLUG = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+")


class HistoryError(Exception):
    """A history error safe to show on stderr."""


@dataclass(frozen=True)
class Repository:
    github_id: int
    slug: str
    visibility: str


@dataclass(frozen=True)
class JobRecord:
    github_id: int
    started_at: int | None
    name: str | None
    configuration: str | None
    status: str | None
    conclusion: str | None
    log_status: str
    log_scope: str
    rank: int
    signatures: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class AttemptRecord:
    run_id: int
    workflow_id: int | None
    workflow_path: str | None
    branch: str | None
    event: str | None
    created_at: int | None
    number: int
    head_sha: str | None
    referenced_workflows: str | None
    started_at: int | None
    status: str | None
    conclusion: str | None
    jobs: tuple[JobRecord, ...]


def _id(value: Any) -> int | None:
    return value if is_int(value) and 0 < value < 2**63 else None


def _text(value: Any, redactor: Redactor, maximum: int = 256) -> str | None:
    if not isinstance(value, str) or not value or len(value) > maximum:
        return None
    clean = redactor.text(value)
    return clean if clean == value and REDACTED not in clean else None


def repository_record(
    metadata: dict[str, Any], redactor: Redactor, allow_private: bool
) -> Repository:
    ident = _id(metadata.get("id"))
    slug = _text(metadata.get("full_name"), redactor)
    visibility = metadata.get("visibility")
    if (
        ident is None
        or slug is None
        or not _SLUG.fullmatch(slug)
        or visibility not in ("public", "private", "internal")
        or metadata.get("private") is not (visibility != "public")
    ):
        raise HistoryError("Repository identity or visibility could not be verified.")
    if visibility != "public" and not allow_private:
        raise HistoryError("Use --allow-private-history to save non-public history.")
    return Repository(ident, slug, visibility)


def _timestamp(value: Any) -> int | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is not None:
            return int(parsed.astimezone(UTC).timestamp() * 1000)
    except (ValueError, OverflowError, OSError):
        pass
    return None


def _configuration(metadata: dict[str, Any], redactor: Redactor) -> str | None:
    labels = metadata.get("labels")
    steps = metadata.get("steps")
    if not isinstance(labels, list) or not 0 < len(labels) <= 32:
        return None
    if not isinstance(steps, list) or not 0 < len(steps) <= 100:
        return None
    clean_labels = []
    for label in labels:
        if (text := _text(label, redactor)) is None:
            return None
        clean_labels.append(text)
    clean_steps = []
    for step in steps:
        if not isinstance(step, dict):
            return None
        number = _id(step.get("number"))
        name = _text(step.get("name"), redactor)
        outcome = _text(step.get("conclusion"), redactor, 32)
        if number is None or name is None or outcome is None:
            return None
        clean_steps.append((number, name, outcome))
    if len({step[0] for step in clean_steps}) != len(clean_steps):
        return None
    group = metadata.get("runner_group_id")
    if group is not None and _id(group) is None:
        return None
    return json.dumps(
        {
            "labels": sorted(set(clean_labels)),
            "steps": sorted(clean_steps),
            "group": group,
        }
    )


def _signatures(
    result: Classification | None, redactor: Redactor
) -> tuple[tuple[str, str], ...]:
    if result is None or result.evidence_status != "downloaded":
        return ()
    items: tuple[Classification | Diagnosis, ...] = (
        result,
        *result.additional_diagnoses,
    )
    found = {}
    for item in items:
        candidate = (
            item
            if isinstance(item, Classification)
            else Classification(
                "downloaded",
                item.category,
                item.message,
                (item.test_id,) if item.test_id else (),
                item.exception_type,
                item.stack_trace,
                primary_test_id=item.test_id,
            )
        )
        digest = item.fingerprint
        category = _text(item.category, redactor, 32)
        evidence = (
            candidate.message,
            candidate.primary_test_id,
            candidate.exception_type,
            *candidate.stack_trace,
        )
        if (
            digest
            and _DIGEST.fullmatch(digest)
            and _text(digest, redactor, 64)
            and category
            and category != "unknown"
            and all(value is None or _text(value, redactor, 8192) for value in evidence)
            and _supported(candidate)
        ):
            found[digest] = category
    return tuple(found.items())


def _referenced_workflows(value: Any, redactor: Redactor) -> str | None:
    if not isinstance(value, list) or len(value) > 32:
        return None
    refs = []
    for item in value:
        if not isinstance(item, dict):
            return None
        path = _text(item.get("path"), redactor)
        sha = _text(item.get("sha"), redactor, 40)
        if path is None or sha is None or not _SHA.fullmatch(sha):
            return None
        refs.append((path, sha))
    return json.dumps(sorted(refs))


def project(
    evidence: Evidence,
    classifications: dict[JobKey, Classification],
    redactor: Redactor,
) -> Iterator[AttemptRecord]:
    for run in evidence.runs:
        run_id = _id(run.metadata.get("id"))
        if run_id is None:
            continue
        for attempt in run.attempts:
            number = _id(attempt.number)
            if number is None:
                continue
            sha = _text(attempt.metadata.get("head_sha"), redactor, 40)
            sha = sha if sha and _SHA.fullmatch(sha) else None
            jobs = []
            for job in attempt.jobs:
                meta = job.metadata
                job_id = _id(meta.get("id"))
                if job_id is None:
                    continue
                status = _text(meta.get("status"), redactor, 32)
                conclusion = _text(meta.get("conclusion"), redactor, 32)
                result = classifications.get((run_id, number, job_id))
                signatures = (
                    _signatures(result, redactor)
                    if sha
                    and status == "completed"
                    and conclusion in {"failure", "timed_out", "startup_failure"}
                    else ()
                )
                scope = "failed_step" if job.log_scope == "failed_step" else "job"
                log_status = (
                    _text(
                        result.evidence_status if result else job.log_status,
                        redactor,
                        32,
                    )
                    or "unknown"
                )
                rank = (
                    (4 if scope == "job" else 3)
                    if signatures
                    else 2
                    if log_status == "downloaded"
                    else 1
                    if log_status in {"truncated", "timed_out", "interrupted"}
                    else 0
                )
                jobs.append(
                    JobRecord(
                        job_id,
                        _timestamp(meta.get("started_at")),
                        _text(meta.get("name"), redactor),
                        _configuration(meta, redactor)
                        if status == "completed"
                        else None,
                        status,
                        conclusion,
                        log_status,
                        scope,
                        rank,
                        signatures,
                    )
                )
            yield AttemptRecord(
                run_id,
                _id(run.metadata.get("workflow_id")),
                _text(run.metadata.get("path"), redactor),
                _text(run.metadata.get("head_branch"), redactor),
                _text(run.metadata.get("event"), redactor),
                _timestamp(run.metadata.get("created_at")),
                number,
                sha,
                _referenced_workflows(
                    attempt.metadata.get("referenced_workflows"), redactor
                ),
                _timestamp(attempt.metadata.get("run_started_at")),
                _text(attempt.metadata.get("status"), redactor, 32),
                _text(attempt.metadata.get("conclusion"), redactor, 32),
                tuple(jobs),
            )
