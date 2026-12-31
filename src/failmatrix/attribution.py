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

"""Conservatively compare grouped failures with exact base-revision evidence."""

import re
from dataclasses import dataclass, replace
from datetime import datetime
from functools import cache

from failmatrix.github import (
    MAX_LOG_BYTES,
    Attempt,
    Evidence,
    GitHubClient,
    GitHubError,
    Job,
    Run,
    is_int,
)
from failmatrix.grouping import FailureGroup, Grouping, classify_job
from failmatrix.security import REDACTED
from failmatrix.workflows import local_workflow_calls

BASELINE_LOG_BYTES = 4 * MAX_LOG_BYTES
MAX_WORKFLOW_FILES = 10
_SHA = re.compile(r"[0-9a-f]{40}", re.I)
_CHECKOUT_COMMAND = re.compile(r'^\[command\].*?\bgit(?:\.exe)?["\x27]?\s+', re.I)
_STEP_COMPATIBILITY = {
    "success": {"success"},
    "failure": {"failure", "success"},
    "timed_out": {"timed_out", "success"},
    "skipped": {"skipped", "success"},
}


@dataclass(frozen=True)
class Reference:
    run_id: int
    attempt: int | None
    job_id: int | None
    workflow_id: int
    sha: str
    url: str
    relation: str
    fingerprint: str | None = None
    excerpt: str | None = None
    pr_job_id: int | None = None
    workflow_blob_sha: str | None = None


@dataclass(frozen=True)
class Verdict:
    group_id: str
    verdict: str
    reasons: list[str]
    baselines: list[Reference]
    pr_reruns: list[Reference]


@dataclass(frozen=True)
class Attribution:
    base_sha: str | None
    base_branch: str | None
    verdicts: list[Verdict]
    unattributed_occurrence_count: int


def _completed_before(baseline: Job, pr: Job) -> bool:
    try:
        baseline_start = datetime.fromisoformat(baseline.metadata["started_at"])
        ended = datetime.fromisoformat(baseline.metadata["completed_at"])
        started = datetime.fromisoformat(pr.metadata["started_at"])
        return (
            all(value.tzinfo is not None for value in (baseline_start, ended, started))
            and baseline_start <= ended <= started
        )
    except (KeyError, TypeError, ValueError):
        return False


def _steps(job: Job) -> list[tuple[int, str, str]]:
    steps = job.metadata.get("steps") or []
    if any(
        not is_int(step.get("number"))
        or not isinstance(step.get("name"), str)
        or not isinstance(step.get("conclusion"), str)
        for step in steps
    ):
        return []
    return [(step["number"], step["name"], step["conclusion"]) for step in steps]


def _same_execution(pr: Job, other: Job) -> bool:
    first, second = _steps(pr), _steps(other)
    labels = set(pr.metadata.get("labels") or ())
    return (
        bool(pr.metadata.get("name") and labels and first)
        and pr.metadata.get("name") == other.metadata.get("name")
        and labels == set(other.metadata.get("labels") or ())
        and pr.metadata.get("runner_group_id") == other.metadata.get("runner_group_id")
        and [(number, name) for number, name, _ in first]
        == [(number, name) for number, name, _ in second]
        and any(status in {"failure", "timed_out"} for _, _, status in first)
        and all(
            baseline in _STEP_COMPATIBILITY.get(status, ())
            for (_, _, status), (_, _, baseline) in zip(first, second, strict=True)
        )
    )


def _passed(pr: Job, other: Job) -> bool:
    return other.metadata.get("conclusion") == "success" and all(
        baseline == "success"
        for (_, _, status), (_, _, baseline) in zip(
            _steps(pr), _steps(other), strict=True
        )
        if status in {"success", "failure", "timed_out"}
    )


def _executed_test_failure(job: Job, group: FailureGroup) -> bool:
    steps = _steps(job)
    return (
        group.category == "test"
        and job.metadata.get("status") == "completed"
        and job.metadata.get("conclusion") == "failure"
        and any(outcome == "failure" for _, _, outcome in steps)
        and all(outcome != "timed_out" for _, _, outcome in steps)
    )


def _same_attempt_configuration(first: Attempt, later: Attempt) -> bool:
    return all(
        first.metadata.get(field) == later.metadata.get(field)
        for field in ("head_sha", "workflow_id", "path", "referenced_workflows")
    )


def _workflow_path(run: Run) -> str:
    return (run.metadata.get("path") or "").partition("@")[0]


def _pr_execution_sha(evidence: Evidence, run: Run, base_sha: str) -> str | None:
    pr = evidence.pull_request or {}
    head = (pr.get("head") or {}).get("sha")
    merge = pr.get("merge_commit_sha")
    sha = run.metadata.get("head_sha")
    event = run.metadata.get("event")
    if event == "push" and sha == head:
        return sha
    if (
        event != "pull_request"
        or not isinstance(merge, str)
        or not _SHA.fullmatch(merge)
    ):
        return None
    if sha == merge:
        return merge
    if sha == head and any(
        item.get("number") == pr.get("number")
        and (item.get("head") or {}).get("sha") == head
        and (item.get("base") or {}).get("sha") == base_sha
        for item in run.metadata.get("pull_requests") or []
    ):
        return merge
    return None


def _fetches_refspec(args: str, refspec: str) -> bool:
    tokens = iter(args.split())
    for token in tokens:
        if token != "-c":
            return token == "fetch" and refspec in tokens
        key, _, value = next(tokens, "").partition("=")
        if not key or not value:
            return False
    return False


def _checkout_recorded(job: Job, number: int, merge: str) -> bool:
    if job.log_status != "downloaded" or job.log_scope != "job" or not job.log:
        return False
    lines = [
        re.sub(r"^\d{4}-\d\d-\d\dT\S+Z\s+", "", line).strip()
        for line in job.log.splitlines()
    ]
    ref = f"refs/remotes/pull/{number}/merge"
    fetched = checked_out = False
    for line, following in zip(lines, lines[1:], strict=False):
        command = _CHECKOUT_COMMAND.match(line)
        if not command:
            continue
        args = line[command.end() :]
        if _fetches_refspec(args, f"+{merge}:{ref}"):
            fetched = True
        elif args.startswith("checkout "):
            checked_out = fetched and args.split()[-1] == ref
        elif checked_out and args == "log -1 --format=%H" and following == merge:
            return True
    return False


def attribute_failures(
    evidence: Evidence, grouping: Grouping, github: GitHubClient
) -> Attribution:
    """Compare gathered jobs using a separate, invocation-scoped request budget."""
    base = (evidence.pull_request or {}).get("base") or {}
    sha, branch = base.get("sha"), base.get("ref")
    if not isinstance(sha, str) or not _SHA.fullmatch(sha) or not branch:
        return Attribution(
            sha,
            branch,
            [
                Verdict(
                    g.group_id,
                    "inconclusive",
                    ["Base revision is unavailable."],
                    [],
                    [],
                )
                for g in grouping.groups
            ],
            grouping.ungrouped_occurrence_count,
        )
    if not grouping.groups:
        return Attribution(sha, branch, [], grouping.ungrouped_occurrence_count)

    api = github.baseline_reader()
    repository = evidence.target.repository
    root = f"https://github.com/{repository}/actions/runs"
    discovery_error: str | None = None
    try:
        candidates = sorted(
            api.baseline_runs(repository, branch, sha), key=lambda r: r.metadata["id"]
        )
    except GitHubError as error:
        candidates = []
        discovery_error = str(error)
    runs = {run.metadata["id"]: run for run in evidence.runs}
    remaining = BASELINE_LOG_BYTES
    fingerprints: dict[int, tuple[str | None, str | None, str | None]] = {}

    @cache
    def workflow_configuration(
        path: str, revision: str
    ) -> tuple[str | None, tuple[str, ...], str | None]:
        try:
            file = api.workflow_file(repository, path, revision)
            return file.sha, local_workflow_calls(file.text), None
        except (GitHubError, ValueError) as error:
            return None, (), str(error)

    @cache
    def verify_workflows(path: str, source: str) -> tuple[str | None, str | None]:
        active: set[str] = set()
        verified: dict[str, str] = {}

        def visit(file_path: str) -> str:
            if file_path in active:
                raise ValueError("Local reusable workflows contain a cycle.")
            if file_path in verified:
                return verified[file_path]
            if len(active) + len(verified) >= MAX_WORKFLOW_FILES:
                raise ValueError("Workflow verification exceeded the file limit.")

            before, _, before_error = workflow_configuration(file_path, sha)
            after, calls, after_error = workflow_configuration(file_path, source)
            if before is None or after is None:
                raise ValueError(before_error or after_error or "Workflow unavailable.")
            if before != after:
                kind = (
                    "Caller workflow"
                    if file_path == path
                    else "Local reusable workflow"
                )
                raise ValueError(f"{kind} changed between revisions.")

            active.add(file_path)
            for callee in calls:
                visit(callee)
            active.remove(file_path)
            verified[file_path] = before
            return before

        try:
            return visit(path), None
        except ValueError as error:
            return None, str(error)

    @cache
    def verified_merge(merge: str, head: str) -> bool:
        try:
            return api.merge_parents(repository, merge) == (sha, head)
        except GitHubError:
            return False

    @cache
    def attempts(run_id: int) -> tuple[list[Attempt], str | None]:
        try:
            run = next(item for item in candidates if item.metadata["id"] == run_id)
            return api.baseline_attempts(repository, run), None
        except GitHubError as error:
            return [], str(error)

    def fingerprint(job: Job) -> tuple[str | None, str | None, str | None]:
        job_id = job.metadata["id"]
        if job_id not in fingerprints:
            fingerprints[job_id] = read_fingerprint(job)
        return fingerprints[job_id]

    def read_fingerprint(job: Job) -> tuple[str | None, str | None, str | None]:
        # The third value is a retrieval failure only. Whether a retrieved
        # fingerprint matches is decided by the caller, which owns the
        # comparison reason (#58).
        nonlocal remaining
        if remaining <= 0:
            return None, None, "Baseline log byte budget exhausted."
        notes: list[str] = []
        try:
            raw, status, downloaded = api.baseline_log(
                repository, job, remaining, notes
            )
        except GitHubError as error:
            remaining -= error.downloaded_log_bytes
            return None, None, " ".join([str(error), *notes])
        remaining -= downloaded
        result = classify_job(
            replace(job, log=api.log_text(raw, status), log_status=status)
        )
        if (
            result.evidence_status != "downloaded"
            or result.category in {None, "unknown"}
            or any(
                REDACTED in value
                for value in (
                    result.message or "",
                    result.primary_test_id or "",
                    result.exception_type or "",
                    *result.stack_trace,
                )
            )
        ):
            reason = (
                f"Baseline log evidence is insufficient ({result.evidence_status})."
            )
            return None, None, " ".join([reason, *notes])
        excerpt = result.message[:600] if result.message else None
        return result.fingerprint, excerpt, None

    def reference(
        run: Run,
        attempt: Attempt | None,
        job: Job | None,
        relation: str,
        *,
        signature: str | None = None,
        excerpt: str | None = None,
    ) -> Reference:
        run_id = run.metadata["id"]
        job_id = job.metadata["id"] if job else None
        url = f"{root}/{run_id}"
        if job:
            url = job.metadata.get("html_url") or f"{url}/job/{job_id}"
        elif attempt:
            url = f"{url}/attempts/{attempt.number}"
        return Reference(
            run_id,
            attempt.number if attempt else None,
            job_id,
            run.metadata["workflow_id"],
            run.metadata["head_sha"],
            url,
            relation,
            signature,
            excerpt,
        )

    def compare(group: FailureGroup) -> Verdict:
        refs: list[Reference] = []
        reruns: list[Reference] = []
        reasons: set[str] = set()
        matches = False
        all_pass = True
        mixed = False
        for occurrence in group.occurrences:
            run = runs[occurrence.run_id]
            workflow_id = run.metadata.get("workflow_id")
            path = _workflow_path(run)
            attempt = next(
                item for item in run.attempts if item.number == occurrence.attempt
            )
            job = next(
                item
                for item in attempt.jobs
                if item.metadata["id"] == occurrence.job_id
            )
            source = _pr_execution_sha(evidence, run, sha)
            pr = evidence.pull_request or {}
            merge = pr.get("merge_commit_sha")
            head = (pr.get("head") or {}).get("sha")
            if (
                source is None
                and run.metadata.get("event") == "pull_request"
                and not run.metadata.get("pull_requests")
                and isinstance(head, str)
                and _SHA.fullmatch(head)
                and run.metadata.get("head_sha") == head
                and isinstance(merge, str)
                and _SHA.fullmatch(merge)
                and is_int(pr.get("number"))
                and _checkout_recorded(job, pr["number"], merge)
                and verified_merge(merge, head)
            ):
                source = merge
                reasons.add(
                    "The checkout log and GitHub merge parents verify the PR revision."
                )
            if workflow_id is None or not path or source is None:
                reasons.add(
                    "The PR workflow configuration or execution revision is unverified."
                )
                all_pass = False
                continue

            for rerun in run.attempts:
                if (
                    not _executed_test_failure(job, group)
                    or rerun.number <= attempt.number
                    or not _same_attempt_configuration(attempt, rerun)
                    or _pr_execution_sha(evidence, Run(rerun.metadata, []), sha)
                    != source
                    or rerun.metadata.get("status") != "completed"
                ):
                    continue
                same_name = [
                    other
                    for other in rerun.jobs
                    if other.metadata.get("name") == job.metadata.get("name")
                ]
                if len(same_name) == 1:
                    other = same_name[0]
                    if (
                        other.metadata.get("status") == "completed"
                        and _same_execution(job, other)
                        and _passed(job, other)
                    ):
                        reruns.append(
                            replace(
                                reference(run, rerun, other, "passing_pr_rerun"),
                                pr_job_id=occurrence.job_id,
                            )
                        )

            if discovery_error:
                reasons.add(discovery_error)
            relevant = [
                item
                for item in candidates
                if item.metadata.get("workflow_id") == workflow_id
            ]
            if not relevant:
                reasons.add("No matching base-branch push run at the exact base SHA.")
                all_pass = False
                continue
            baseline_blob, workflow_error = verify_workflows(path, source)
            if workflow_error:
                reasons.add(workflow_error)
            passed = False
            blocked = False
            first_ref = len(refs)
            matching_test_attempts: dict[int, int] = {}
            passing_attempts: dict[int, int] = {}
            for baseline in relevant:
                if not baseline_blob or _workflow_path(baseline) != path:
                    refs.append(
                        reference(baseline, None, None, "incompatible_configuration")
                    )
                    reasons.add(
                        "Identical workflow configuration could not be verified."
                    )
                    blocked = True
                    continue
                baseline_attempts, error = attempts(baseline.metadata["id"])
                if error:
                    refs.append(reference(baseline, None, None, "unavailable_attempts"))
                    reasons.add(error)
                    blocked = True
                    continue
                for baseline_attempt in baseline_attempts:
                    jobs = [
                        item
                        for item in baseline_attempt.jobs
                        if item.metadata.get("name") == job.metadata.get("name")
                    ]
                    if (
                        baseline_attempt.metadata.get("head_sha") != sha
                        or baseline_attempt.metadata.get("status") != "completed"
                        or len(jobs) != 1
                    ):
                        refs.append(
                            reference(
                                baseline, baseline_attempt, None, "unverified_attempt"
                            )
                        )
                        reasons.add(
                            "Baseline attempt incomplete or matching job ambiguous."
                        )
                        blocked = True
                        continue
                    other = jobs[0]
                    if (
                        other.metadata.get("status") != "completed"
                        or not _same_execution(job, other)
                        or not _completed_before(other, job)
                    ):
                        refs.append(
                            reference(
                                baseline,
                                baseline_attempt,
                                other,
                                "incompatible_execution",
                            )
                        )
                        reasons.add(
                            "Baseline job execution, configuration or timing differed."
                        )
                        blocked = True
                        continue
                    if _passed(job, other):
                        refs.append(
                            reference(
                                baseline, baseline_attempt, other, "passing_baseline"
                            )
                        )
                        run_id = baseline.metadata["id"]
                        passing_attempts[run_id] = max(
                            passing_attempts.get(run_id, 0), baseline_attempt.number
                        )
                        passed = True
                        continue
                    if other.metadata.get("conclusion") in {"failure", "timed_out"}:
                        seen, excerpt, error = fingerprint(other)
                        if seen is not None and seen == group.fingerprint:
                            matches = True
                            relation = "matching_baseline_failure"
                            if _executed_test_failure(other, group):
                                run_id = baseline.metadata["id"]
                                number = baseline_attempt.number
                                matching_test_attempts[run_id] = min(
                                    matching_test_attempts.get(run_id, number), number
                                )
                        elif seen:
                            relation = "different_failure"
                            reasons.add("Baseline failure fingerprint differs.")
                        else:
                            relation = "insufficient_baseline_log"
                            if error:
                                reasons.add(error)
                        refs.append(
                            reference(
                                baseline,
                                baseline_attempt,
                                other,
                                relation,
                                signature=seen,
                                excerpt=excerpt,
                            )
                        )
                        blocked = True
                    else:
                        refs.append(
                            reference(
                                baseline,
                                baseline_attempt,
                                other,
                                "unverified_conclusion",
                            )
                        )
                        reasons.add(
                            "Baseline job did not complete a comparable execution."
                        )
                        blocked = True
            all_pass &= passed and not blocked
            for index in range(first_ref, len(refs)):
                ref = refs[index]
                refs[index] = replace(
                    ref, pr_job_id=occurrence.job_id, workflow_blob_sha=baseline_blob
                )
            mixed |= _executed_test_failure(job, group) and any(
                passing_attempts.get(run_id, 0) > attempt_number
                for run_id, attempt_number in matching_test_attempts.items()
            )

        baselines = list(dict.fromkeys(refs))
        pr_reruns = list(dict.fromkeys(reruns))
        if pr_reruns or mixed:
            verdict = "possible flaky behavior"
            if pr_reruns:
                reasons.add("A later comparable attempt of the same PR run passed.")
            if mixed:
                reasons.add(
                    "A later attempt of the same baseline run passed "
                    "after the matching test failure."
                )
        elif matches:
            verdict = "observed pre-existing failure"
            reasons.add(
                "A comparable base job reproduced the exact failure before the PR job."
            )
        elif all_pass:
            verdict = "suspected PR regression"
            reasons.add(
                "Every affected execution had a comparable pass at the exact base SHA."
            )
        else:
            verdict = "inconclusive"
        return Verdict(group.group_id, verdict, sorted(reasons), baselines, pr_reruns)

    return Attribution(
        sha,
        branch,
        [compare(group) for group in grouping.groups],
        grouping.ungrouped_occurrence_count,
    )
