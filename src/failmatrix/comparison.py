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

"""Compare explicit CI failure observations within verified PR revisions."""

import hashlib
import json
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import cache
from typing import Any

from failmatrix.history.models import AttemptRecord, Repository

MAX_PRS = 10
MAX_OBSERVATIONS = 50_000


@dataclass(frozen=True)
class Revision:
    number: int
    head: str
    base: str
    observed_at: int
    complete: bool


@dataclass(frozen=True)
class LinkedAttempt:
    record: AttemptRecord
    workflow_digest: str | None
    provenance: str
    complete: bool
    steps: dict[tuple[int, str], int] = field(default_factory=dict)


@dataclass(frozen=True)
class Observation:
    pr: int
    base: str
    run_id: int
    attempt: int
    job_id: int
    workflow_id: int | None
    workflow_path: str | None
    workflow_digest: str | None
    event: str | None
    provenance: str
    inventory_complete: bool
    attempt_status: str | None
    attempt_conclusion: str | None
    name: str | None
    configuration: str | None
    status: str | None
    conclusion: str | None
    started_at: int | None
    log_status: str
    log_scope: str
    version: int | None
    fingerprint: str | None
    category: str | None
    step: int | None

    @property
    def key(self) -> tuple[int, int, int]:
        return self.run_id, self.attempt, self.job_id


def _time(value: int | None) -> str | None:
    return (
        datetime.fromtimestamp(value / 1000, UTC).isoformat().replace("+00:00", "Z")
        if value is not None
        else None
    )


def _context(
    row: Observation,
    step: int,
    names: Counter[tuple[int, int, int, str | None]],
    *,
    outcome: str,
) -> str | None:
    if (
        not row.inventory_complete
        or row.attempt_status != "completed"
        or row.attempt_conclusion not in {"success", "failure"}
        or row.status != "completed"
        or not all(
            (
                row.workflow_id,
                row.workflow_path,
                row.workflow_digest,
                row.event,
                row.name,
                row.configuration,
            )
        )
        or names[row.pr, row.run_id, row.attempt, row.name] != 1
    ):
        return None
    assert row.configuration is not None
    try:
        config = json.loads(row.configuration)
        steps = config["steps"]
        prior = [(n, result) for n, _, result in steps if n < step]
        if (
            any(result not in {"success", "skipped"} for _, result in prior)
            or next((result for n, _, result in steps if n == step), None) != outcome
        ):
            return None
        fields = [
            row.base,
            row.workflow_id,
            (row.workflow_path or "").partition("@")[0],
            row.workflow_digest,
            row.event,
            row.name,
            config["group"],
            config["labels"],
            [(n, name) for n, name, _ in steps],
            step,
            prior,
        ]
    except (ValueError, KeyError, TypeError):
        return None
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()


def compare(
    repo: Repository,
    selected: list[int],
    revisions: list[Revision],
    observations: list[Observation],
    notes: list[str],
    *,
    since: int | None = None,
    until: int | None = None,
    offline: bool = False,
) -> dict[str, Any]:
    root = f"https://github.com/{repo.slug}"
    revisions_by_pr = {item.number: item for item in revisions}
    unique_jobs = {(row.pr, row.key): row for row in observations}
    run_owners: dict[int, set[int]] = defaultdict(set)
    for row in unique_jobs.values():
        run_owners[row.run_id].add(row.pr)
    names = Counter(
        (row.pr, row.run_id, row.attempt, row.name) for row in unique_jobs.values()
    )

    def in_window(row: Observation) -> bool:
        return (
            since is None or row.started_at is not None and row.started_at >= since
        ) and (until is None or row.started_at is not None and row.started_at < until)

    peers = defaultdict(list)
    for row in unique_jobs.values():
        if in_window(row):
            peers[row.pr, row.workflow_id, row.name].append(row)

    @cache
    def passing_context(
        pr: int, workflow: int | None, name: str | None, step: int
    ) -> str | None:
        revision = revisions_by_pr.get(pr)
        candidates = peers[pr, workflow, name]
        if not revision or not revision.complete or not candidates:
            return None
        expected = None
        for candidate in candidates:
            if candidate.conclusion != "success":
                return None
            context = _context(candidate, step, names, outcome="success")
            if context is None or (expected is not None and context != expected):
                return None
            expected = context
        return expected

    buckets: dict[
        tuple[int | None, str, str | None, int | None],
        dict[tuple[int, tuple[int, int, int]], Observation],
    ] = defaultdict(dict)
    signature_prs = defaultdict(set)
    for row in observations:
        if row.fingerprint is None or not in_window(row):
            continue
        context = (
            _context(row, row.step, names, outcome="failure") if row.step else None
        )
        key = (row.version, row.fingerprint)
        signature_prs[key].add(row.pr)
        buckets[(*key, context, None if context else row.pr)][row.pr, row.key] = row

    findings = []
    for (version, fingerprint, context, _), items in buckets.items():
        rows = sorted(items.values(), key=lambda row: (row.pr, row.key))
        first = rows[0]
        affected = sorted({row.pr for row in rows})
        jobs: dict[tuple[int, int, int], dict[str, Any]] = {}
        for row in rows:
            run_url = f"{root}/actions/runs/{row.run_id}"
            entry = jobs.setdefault(
                row.key,
                {
                    "run_id": row.run_id,
                    "attempt": row.attempt,
                    "job_id": row.job_id,
                    "workflow_id": row.workflow_id,
                    "workflow_path": row.workflow_path,
                    "job_name": row.name,
                    "started_at": _time(row.started_at),
                    "step_number": row.step,
                    "log_status": row.log_status,
                    "log_scope": row.log_scope,
                    "pull_requests": [],
                    "run_url": run_url,
                    "attempt_url": f"{run_url}/attempts/{row.attempt}",
                    "job_url": f"{run_url}/job/{row.job_id}",
                },
            )
            entry["pull_requests"].append(
                {"number": row.pr, "association": row.provenance}
            )
        other_hits = sorted(signature_prs[version, fingerprint] - set(affected))
        passing_peers: list[int] = []
        if context and len(affected) == 1 and not other_hits and first.step is not None:
            passing_peers = [
                pr
                for pr in selected
                if pr != first.pr
                and passing_context(pr, first.workflow_id, first.name, first.step)
                == context
            ]
        if len(affected) > 1:
            independent = {row.pr for row in rows if len(run_owners[row.run_id]) == 1}
            status = "shared" if len(independent) > 1 else "insufficient_evidence"
        elif passing_peers and len(passing_peers) == len(selected) - 1:
            status = "potentially_pr_specific"
        else:
            status = "observed_in_one_pr"
        times = [row.started_at for row in rows if row.started_at is not None]
        categories = sorted({row.category for row in rows if row.category})
        signals = set(categories)
        findings.append(
            {
                "fingerprint_version": version,
                "fingerprint": fingerprint,
                "status": status,
                "recurring": bool(context and len({row.run_id for row in rows}) > 1),
                "context": "matching_observed_configuration"
                if context
                else "unverified",
                "context_id": context,
                "base_sha": first.base,
                "categories": categories,
                "signal": (
                    "infrastructure_like_symptom"
                    if signals and signals <= {"network", "resource", "timeout"}
                    else "test_or_source_diagnostic"
                    if signals and signals <= {"test", "lint", "typecheck"}
                    else "other_diagnostic"
                ),
                "affected_prs": affected,
                "other_context_prs": other_hits,
                "comparable_successful_step_prs": sorted(passing_peers),
                "occurrence_count": len(jobs),
                "first_seen": _time(min(times)) if times else None,
                "last_seen": _time(max(times)) if times else None,
                "occurrences": [jobs[key] for key in sorted(jobs)],
            }
        )
    findings.sort(
        key=lambda item: (
            item["fingerprint_version"],
            item["fingerprint"],
            item["affected_prs"],
            item["context_id"] or "",
        )
    )
    coverage = []
    supported = {(row.pr, row.key) for row in observations if row.fingerprint}
    for pr in sorted(selected):
        revision = revisions_by_pr.get(pr)
        jobs_for_pr = [row for (number, _), row in unique_jobs.items() if number == pr]
        logs = Counter(
            f"{row.log_status}:{row.log_scope}"
            for row in jobs_for_pr
            if row.conclusion in {"failure", "timed_out", "startup_failure"}
        )
        coverage.append(
            {
                "number": pr,
                "url": f"{root}/pull/{pr}",
                "head_sha": revision.head if revision else None,
                "base_sha": revision.base if revision else None,
                "inventory": "complete"
                if revision and revision.complete and jobs_for_pr
                else "partial"
                if revision
                else "unavailable",
                "jobs": len(jobs_for_pr),
                "failed_job_logs": dict(sorted(logs.items())),
                "unverified_workflow_jobs": sum(
                    row.workflow_digest is None for row in jobs_for_pr
                ),
                "failed_jobs_without_supported_signature": sum(
                    (row.pr, row.key) not in supported
                    for row in jobs_for_pr
                    if row.conclusion in {"failure", "timed_out", "startup_failure"}
                ),
            }
        )
    return {
        "schema_version": 1,
        "repository": {"id": repo.github_id, "slug": repo.slug},
        "selection": {
            "prs": sorted(selected),
            "offline": offline,
            "since": _time(since),
            "until": _time(until),
        },
        "coverage": coverage,
        "findings": findings,
        "notes": sorted(set(notes)),
        "interpretation": (
            "Signature matches and diagnostic categories do not establish cause."
        ),
    }
