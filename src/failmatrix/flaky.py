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

"""Evaluate explicit test observations in comparable CI contexts."""

import hashlib
import json
from collections import Counter, defaultdict
from collections.abc import Iterable
from typing import Any

from failmatrix.history.models import HistoryError

_MAX_OBSERVATIONS = 50_000


def _comparison_context(row: Any) -> tuple[str | None, str | None]:
    if row["context_conflict"]:
        return None, "conflicting execution context"
    if (
        row["attempt_status"] != "completed"
        or row["job_status"] != "completed"
        or row["attempt_conclusion"] not in {"success", "failure"}
        or row["job_conclusion"] not in {"success", "failure"}
    ):
        return None, "execution did not complete normally"
    if row["job_name_count"] != 1:
        return None, "ambiguous job name"
    if any(
        row[field] is None
        for field in (
            "workflow_id",
            "workflow_path",
            "event",
            "head_sha",
            "job_name",
            "configuration",
            "referenced_workflows",
            "started_at",
        )
    ):
        return None, "missing comparable execution metadata"
    try:
        config = json.loads(row["configuration"])
        steps = config["steps"]
        prior = [
            (number, result)
            for number, _, result in steps
            if number < row["step_number"]
        ]
        outcome = next(
            (result for n, _, result in steps if n == row["step_number"]), None
        )
        if outcome not in {"success", "failure"} or any(
            result not in {"success", "skipped"} for _, result in prior
        ):
            return None, "test step did not execute in a comparable setup"
        fields = [
            row["event"],
            row["job_name"],
            row["step_number"],
            json.loads(row["referenced_workflows"]),
            config["group"],
            config["labels"],
            [(n, name) for n, name, _ in steps],
            prior,
            row["context_digest"],
        ]
    except (ValueError, TypeError, KeyError):
        return None, "invalid saved execution metadata"
    return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest(), None


def detect(rows: Iterable[Any]) -> list[dict[str, Any]]:
    groups: dict[tuple[Any, ...], dict[str, Any]] = {}
    last_id = None
    context: str | None = None
    reason: str | None = None
    # Per-report metadata is reused across all test rows.
    contexts: dict[int, tuple[str | None, str | None]] = {}
    for count, row in enumerate(rows, start=1):
        if count > _MAX_OBSERVATIONS:
            raise HistoryError("Too many test observations. Narrow the flaky filters.")
        report_id = row["report_id"]
        if report_id != last_id:
            if report_id not in contexts:
                contexts[report_id] = _comparison_context(row)
            context, reason = contexts[report_id]
            last_id = report_id
        key = (
            row["repository_id"],
            row["workflow_id"],
            row["head_sha"],
            row["test_id"],
            context,
            row["workflow_path"],
        )
        if key not in groups:
            groups[key] = {
                "repository_id": row["repository_id"],
                "repository": row["repository"],
                "workflow_id": row["workflow_id"],
                "workflow": row["workflow_path"],
                "head_sha": row["head_sha"],
                "test_id": row["test_id"],
                "context": context,
                "excluded": Counter(),
                "evidence": [],
            }
        entry = groups[key]
        outcome = row["outcome"]
        if reason or outcome not in {"passed", "failed"}:
            entry["excluded"][reason or f"test outcome: {outcome}"] += 1
            continue
        root = f"https://github.com/{row['repository']}/actions/runs/{row['run_id']}"
        entry["evidence"].append(
            {
                "run_id": row["run_id"],
                "attempt": row["attempt"],
                "job_id": row["job_id"],
                "step_number": row["step_number"],
                "outcome": outcome,
                "attempt_url": f"{root}/attempts/{row['attempt']}",
                "job_url": f"{root}/job/{row['job_id']}",
                "report_complete": bool(row["complete"]),
                "provenance": "trusted_source_manifest_bound_to_saved_github_job",
            }
        )

    for entry in groups.values():
        _evaluate(entry)
    return sorted(
        groups.values(),
        key=lambda entry: (
            entry["repository"].casefold(),
            entry["repository_id"],
            entry["workflow"] or "",
            entry["head_sha"] or "",
            entry["test_id"],
            entry["context"] or "",
        ),
    )


def _evaluate(entry: dict[str, Any]) -> None:
    attempts = Counter((item["run_id"], item["attempt"]) for item in entry["evidence"])
    accepted = []
    histories = defaultdict(list)
    for item in entry["evidence"]:
        key = item["run_id"], item["attempt"]
        if attempts[key] != 1:
            entry["excluded"]["ambiguous samples in one attempt"] += 1
            continue
        accepted.append(item)
        histories[item["run_id"]].append(item)
    entry["evidence"] = accepted
    passes = sum(item["outcome"] == "passed" for item in accepted)
    fails = len(accepted) - passes
    transitions = 0
    for history in histories.values():
        pending_fail = False
        for sample in sorted(history, key=lambda item: item["attempt"]):
            if sample["outcome"] == "failed":
                pending_fail = True
            elif pending_fail:
                transitions += 1
                pending_fail = False
    if transitions:
        verdict = "suspected_flaky"
        confidence = "high" if transitions >= 2 else "moderate"
        explanation = (
            f"{transitions} comparable failure-to-pass transition(s) in the same run."
        )
    elif not passes and len(histories) >= 2:
        verdict, confidence = "recurring_failure", "moderate"
        explanation = "Comparable failures in distinct runs without an observed pass."
    else:
        verdict, confidence = "insufficient_evidence", "none"
        explanation = "No comparable failure-to-pass sequence or repeated failing runs."
    entry.update(
        verdict=verdict,
        confidence=confidence,
        explanation=explanation,
        verified_passes=passes,
        verified_failures=fails,
        failure_frequency=fails / (fails + passes) if accepted else None,
        excluded=dict(sorted(entry["excluded"].items())),
    )
