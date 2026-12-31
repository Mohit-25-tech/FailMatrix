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

"""Render cross-PR comparisons without passing through CI log bodies."""

from typing import Any

from failmatrix.reporting import _inline
from failmatrix.security import github_source_url


def render(report: dict[str, Any], *, markdown: bool) -> str:
    def inline(value: object) -> str:
        return _inline(value, markdown=markdown)

    def source(label: str, address: str) -> str:
        url = github_source_url(address)
        if not url:
            return label
        return f"[{label}]({url})" if markdown else f"{label} {url}"

    slug = inline(report["repository"]["slug"])
    title = f"Cross-PR comparison for {slug}"
    lines = [f"# {title}" if markdown else title, "", report["interpretation"], ""]
    for row in report["coverage"]:
        pr = source(f"PR #{row['number']}", row["url"])
        lines.append(
            f"- {pr} · {row['inventory']} inventory · {row['jobs']} jobs · "
            f"{row['failed_jobs_without_supported_signature']} failed jobs without "
            f"a supported signature · {row['unverified_workflow_jobs']} jobs with "
            "unverified workflow context"
        )
        if row["failed_job_logs"]:
            statuses = ", ".join(
                f"{key} ({count})" for key, count in row["failed_job_logs"].items()
            )
            lines.append(f"  Log evidence: {inline(statuses)}")
    if not report["findings"]:
        lines.extend(["", "No supported failure signatures were observed in scope."])
    for finding in report["findings"]:
        status = inline(finding["status"].replace("_", " "))
        occurrence_count = finding["occurrence_count"]
        prs = ", ".join(f"#{number}" for number in finding["affected_prs"])
        descriptor = f"{status} · {occurrence_count} occurrence(s) · PRs {prs}"
        lines.extend(["", f"## {descriptor}" if markdown else descriptor, ""])
        fingerprint = f"v{finding['fingerprint_version']} {finding['fingerprint']}"
        signal = inline(finding["signal"].replace("_", " "))
        lines.append(f"Signature {inline(fingerprint)} · {signal}")
        context = inline(finding["context"].replace("_", " "))
        lines.append(
            f"Context: {context}" + (" · recurring" if finding["recurring"] else "")
        )
        first, last = (
            finding["first_seen"] or "unknown",
            finding["last_seen"] or "unknown",
        )
        lines.append(f"First seen {inline(first)} · last seen {inline(last)}")
        if finding["other_context_prs"]:
            peers = ", ".join(f"#{number}" for number in finding["other_context_prs"])
            lines.append(f"Also observed outside this verified context in {peers}.")
        for job in finding["occurrences"]:
            link = source(f"Job {job['job_id']}", job["job_url"])
            attempt = source(f"attempt {job['attempt']}", job["attempt_url"])
            lines.append(
                f"- {link} · {attempt} · {inline(job['job_name'] or 'unknown job')}"
            )
    if report["notes"]:
        lines.extend(["", *(f"- {inline(note)}" for note in report["notes"])])
    return "\n".join(lines)
