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

"""Collect and project read-only cross-PR evidence under one client budget."""

import hashlib
import json
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from functools import cache
from typing import Any

from failmatrix.classification import Classification, Diagnosis
from failmatrix.comparison import MAX_OBSERVATIONS, LinkedAttempt, Observation, Revision
from failmatrix.github import (
    FAILED,
    MAX_TOTAL_LOG_BYTES,
    Attempt,
    Evidence,
    GitHubClient,
    GitHubError,
    Run,
    Target,
    is_int,
)
from failmatrix.grouping import JobKey, classify_job
from failmatrix.history.models import (
    FINGERPRINT_VERSION,
    HistoryError,
    Repository,
    _configuration,
    project,
)
from failmatrix.history.storage import SQLiteStore
from failmatrix.security import Redactor
from failmatrix.workflows import workflow_chain


def _object(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _sha(value: Any) -> str | None:
    return (
        value
        if isinstance(value, str)
        and len(value) == 40
        and all(char in "0123456789abcdef" for char in value)
        else None
    )


def _provenance(
    revision: Revision,
    evidence: Evidence,
    run: Run,
    merge: str | None,
    verify: Callable[[str], bool],
) -> str | None:
    meta = run.metadata
    if meta.get("event") != "pull_request" or meta.get("head_sha") not in (
        revision.head,
        merge,
    ):
        return None
    sha = _sha(meta.get("head_sha"))
    if sha is None:
        return None
    pr = evidence.pull_request or {}
    pr_head = _object(pr.get("head"))
    expected_fork = _object(pr_head.get("repo")).get("id")
    reported_fork = _object(meta.get("head_repository")).get("id")
    merge_repository = _object(_object(pr.get("base")).get("repo")).get("id")
    merge_in_base = sha == merge and reported_fork == merge_repository
    if (
        expected_fork
        and reported_fork
        and reported_fork != expected_fork
        and not merge_in_base
    ):
        return None
    refs = meta.get("pull_requests")
    if refs:
        if not isinstance(refs, list):
            return None
        for item in refs:
            ref = _object(item)
            if (
                is_int(ref.get("number"))
                and ref["number"] == revision.number
                and _object(ref.get("head")).get("sha") == revision.head
                and _object(ref.get("base")).get("sha") == revision.base
            ):
                return "github_pr_reference"
        return None
    if merge and sha == merge and verify(merge):
        return "verified_merge"
    return None


@dataclass
class _Pending:
    revision: Revision
    evidence: Evidence
    runs: list[Run]
    merge: str | None
    complete: bool
    links: list[LinkedAttempt] = field(default_factory=list)


def _discovery(api: GitHubClient, repo: Repository, number: int) -> _Pending:
    target = Target(repo.slug, "pr", number)
    pr = api.pull_request(target)
    base = _object(pr.get("base"))
    base_repository = _object(base.get("repo"))
    head, base_sha = _sha(_object(pr.get("head")).get("sha")), _sha(base.get("sha"))
    if (
        not is_int(pr.get("number"))
        or pr["number"] != number
        or head is None
        or base_sha is None
        or not is_int(base_repository.get("id"))
        or base_repository["id"] != repo.github_id
    ):
        raise GitHubError("PR revision or base repository could not be verified.")
    revision = Revision(number, head, base_sha, time.time_ns() // 1_000_000, False)
    evidence = Evidence(target, pr)
    pr = {**pr, "merge_commit_sha": _sha(pr.get("merge_commit_sha"))}
    evidence.pull_request = pr
    try:
        runs = api.comparison_runs(evidence)
    except (GitHubError, KeyError, TypeError, AttributeError) as error:
        evidence.notes.append(
            str(error)
            if isinstance(error, GitHubError)
            else "Invalid workflow listing."
        )
        runs = []
    return _Pending(
        revision,
        evidence,
        runs,
        pr["merge_commit_sha"],
        bool(runs) and not evidence.notes,
    )


def collect(
    api: GitHubClient,
    repo: Repository,
    selected: list[int],
    store: SQLiteStore,
    redactor: Redactor,
    *,
    save: bool,
) -> tuple[list[Revision], list[Observation], list[str]]:
    pending = []
    notes: list[str] = []

    @cache
    def parents(sha: str) -> tuple[str, ...]:
        try:
            return api.merge_parents(repo.slug, sha)
        except GitHubError:
            return ()

    @cache
    def digest(path: str, sha: str) -> str | None:
        try:
            chain = workflow_chain(
                path, lambda name: api.workflow_file(repo.slug, name, sha)
            )
        except (ValueError, GitHubError):
            return None
        return hashlib.sha256(json.dumps([1, chain]).encode()).hexdigest()

    for number in selected:
        try:
            pending.append(_discovery(api, repo, number))
        except GitHubError as error:
            notes.append(f"PR #{number}: {error}")

    def attempts(item: _Pending) -> Iterator[tuple[Run, Attempt, bool, str]]:
        def verified(sha: str) -> bool:
            return parents(sha) == (item.revision.base, item.revision.head)

        for run in item.runs:
            source = _provenance(
                item.revision, item.evidence, run, item.merge, verified
            )
            if not source:
                item.complete = False
                continue
            before = len(item.evidence.notes)
            try:
                for attempt, complete in api.comparison_attempts(
                    item.evidence.target, run, item.evidence.notes
                ):
                    meta = attempt.metadata
                    if (
                        meta.get("head_sha") != run.metadata["head_sha"]
                        or meta.get("id") != run.metadata.get("id")
                        or meta.get("run_attempt") != attempt.number
                        or meta.get("workflow_id") != run.metadata.get("workflow_id")
                    ):
                        item.complete = False
                        continue
                    ids = [job.metadata.get("id") for job in attempt.jobs]
                    if any(not is_int(value) or not 0 < value < 2**63 for value in ids):
                        item.complete = False
                        continue
                    if len(set(ids)) != len(ids):
                        item.complete = False
                        continue
                    complete = (
                        complete and bool(ids) and meta.get("status") == "completed"
                    )
                    item.complete &= complete
                    yield run, attempt, complete, source
            except GitHubError as error:
                item.evidence.notes.append(str(error))
                if error.partial:
                    item.complete = False
                    return
            item.complete &= len(item.evidence.notes) == before

    # Round-robin inventory collection leaves all selected PRs a chance to contribute.
    current = pending
    inventory = [attempts(item) for item in current]
    remaining = MAX_TOTAL_LOG_BYTES
    observations: list[Observation] = []
    capped = False
    timed_out = False
    cache_ok = True
    while inventory and not capped and not timed_out:
        inventory_next = []
        pending_next = []
        for item, iterator in zip(current, inventory, strict=True):
            result = next(iterator, None)
            if result is None:
                continue
            inventory_next.append(iterator)
            pending_next.append(item)
            run, attempt, complete, source = result
            run_id = run.metadata["id"]
            sha = attempt.metadata["head_sha"]
            path = run.metadata.get("path")
            workflow = None
            if (
                isinstance(path, str)
                and item.merge
                and parents(item.merge) == (item.revision.base, item.revision.head)
            ):
                path = path.partition("@")[0]
                workflow = digest(path, item.merge)
                if sha != item.merge and digest(path, sha) != workflow:
                    workflow = None
            cached: dict[int, list[dict[str, Any]]] = {}
            if cache_ok:
                try:
                    cached = store.comparison_cache(repo, run_id, attempt.number, sha)
                except HistoryError as error:
                    cache_ok = False
                    notes.append(str(error))
            if not complete or workflow is None:
                item.complete = False
            # Project and release one log at a time. Reuse only context-matched,
            # supported full-job evidence; retry weaker historical observations.
            jobs = []
            steps = {}
            for job in sorted(attempt.jobs, key=lambda value: value.metadata["id"]):
                if api.comparison_expired():
                    timed_out = True
                    break
                if len(observations) >= MAX_OBSERVATIONS:
                    capped = True
                    break
                meta = job.metadata
                job_id = meta["id"]
                history = cached.get(job_id, [])
                context = _configuration(meta, redactor)
                reusable = (
                    bool(history)
                    and context is not None
                    and meta.get("status") == "completed"
                    and meta.get("conclusion") in FAILED
                    and history[0]["evidence_rank"] == 4
                    and history[0]["conclusion"] == meta["conclusion"]
                    and history[0]["configuration"] == context
                )
                needs_step_context = (
                    reusable and workflow and not any(row["step"] for row in history)
                )
                classifications: dict[JobKey, Classification] = {}
                if (
                    (not reusable or needs_step_context)
                    and meta.get("status") == "completed"
                    and meta.get("conclusion") in FAILED
                ):
                    if remaining:
                        remaining -= api.comparison_log(
                            item.evidence.target, job, remaining, item.evidence.notes
                        )
                    else:
                        job.log_status = "budget_exhausted"
                    classifications[run_id, attempt.number, job_id] = classify_job(job)
                partial = Evidence(
                    item.evidence.target,
                    runs=[
                        Run(
                            run.metadata,
                            [Attempt(attempt.number, attempt.metadata, [job])],
                        )
                    ],
                )
                record = next(project(partial, classifications, redactor))
                job.log = None
                summary = record.jobs[0]
                if reusable and summary.rank < 4:
                    summary = replace(
                        summary,
                        log_status="downloaded",
                        log_scope="job",
                        rank=4,
                        signatures=tuple(
                            (r["fingerprint"], r["category"]) for r in history
                        ),
                    )
                    for row in history:
                        if row["step"]:
                            steps[job_id, row["fingerprint"]] = row["step"]
                if classifications and summary.log_status == "downloaded":
                    classification = next(iter(classifications.values()))
                    named = (
                        [_object(step) for step in meta.get("steps", [])]
                        if context
                        else []
                    )
                    diagnoses: tuple[Classification | Diagnosis, ...] = (
                        classification,
                        *classification.additional_diagnoses,
                    )
                    for diagnosis in diagnoses:
                        matches = [
                            step
                            for step in named
                            if step["name"] == diagnosis.failed_step
                        ]
                        if (
                            len(matches) == 1
                            and matches[0]["conclusion"] == "failure"
                            and diagnosis.fingerprint
                            and not classification.diagnoses_limited
                        ):
                            steps[job_id, diagnosis.fingerprint] = matches[0]["number"]
                signatures = summary.signatures or ((None, None),)
                if len(observations) + len(signatures) > MAX_OBSERVATIONS:
                    capped = True
                    break
                jobs.append(summary)
                observations.extend(
                    Observation(
                        item.revision.number,
                        item.revision.base,
                        run_id,
                        attempt.number,
                        job_id,
                        record.workflow_id,
                        record.workflow_path,
                        workflow,
                        record.event,
                        source,
                        complete,
                        record.status,
                        record.conclusion,
                        summary.name,
                        summary.configuration,
                        summary.status,
                        summary.conclusion,
                        summary.started_at,
                        summary.log_status,
                        summary.log_scope,
                        FINGERPRINT_VERSION if fingerprint else None,
                        fingerprint,
                        category,
                        steps.get((job_id, fingerprint)) if fingerprint else None,
                    )
                    for fingerprint, category in signatures
                )
            record = next(
                project(
                    Evidence(
                        item.evidence.target,
                        runs=[
                            Run(
                                run.metadata,
                                [Attempt(attempt.number, attempt.metadata, [])],
                            )
                        ],
                    ),
                    {},
                    redactor,
                )
            )
            item.links.append(
                LinkedAttempt(
                    replace(record, jobs=tuple(jobs)),
                    workflow,
                    source,
                    complete and not capped and not timed_out,
                    steps,
                )
            )
            if capped or timed_out:
                break
        inventory, current = inventory_next, pending_next

    if capped:
        notes.append("Observation limit reached. Narrow the PR selection.")
    if (budget := api.comparison_limit()) is not None:
        notes.append(budget)
    revisions = []
    for item in pending:
        revision = replace(
            item.revision, complete=item.complete and not capped and not timed_out
        )
        revisions.append(revision)
        notes.extend(f"PR #{revision.number}: {note}" for note in item.evidence.notes)
        if save:
            try:
                store.save(
                    repo,
                    (link.record for link in item.links),
                    comparison=(revision, item.links),
                )
            except HistoryError as error:
                notes.append(f"PR #{revision.number}: History save failed. {error}")
    return revisions, observations, notes
