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

"""Render historical test outcome comparisons."""

import json
import re
from pathlib import Path
from typing import Annotated, Any

import typer

from failmatrix.flaky import detect
from failmatrix.history.cli import _date, report_error
from failmatrix.history.models import HistoryError
from failmatrix.history.storage import SQLiteStore
from failmatrix.reporting import _inline
from failmatrix.security import clean_text, github_source_url


def flaky(
    db: Annotated[Path | None, typer.Option(help="Local history database.")] = None,
    repo: Annotated[str | None, typer.Option(help="Repository OWNER/REPO.")] = None,
    workflow: Annotated[str | None, typer.Option(help="Exact workflow path.")] = None,
    test: Annotated[str | None, typer.Option(help="Exact test identity.")] = None,
    since: Annotated[str | None, typer.Option(help="Inclusive UTC date.")] = None,
    until: Annotated[str | None, typer.Option(help="Exclusive UTC date.")] = None,
    format: Annotated[
        str, typer.Option(help="Output format: terminal, markdown, or json.")
    ] = "terminal",
) -> None:
    """Compare explicit historical test outcomes offline."""
    if format not in {"terminal", "markdown", "json"}:
        raise typer.BadParameter(
            "Use terminal, markdown, or json.", param_hint="--format"
        )
    start = _date(since) if since is not None else None
    end = _date(until) if until is not None else None
    if start is not None and end is not None and start >= end:
        raise typer.BadParameter("--until must follow --since.")
    store = SQLiteStore(db)
    try:
        if store.status() is None:
            raise HistoryError(
                "Run history init and import trusted test results first."
            )
        with store.test_results(
            repo=repo, workflow=workflow, test_id=test, since=start, until=end
        ) as rows:
            results = detect(rows)
    except HistoryError as error:
        report_error(error)
        return
    if format == "json":
        typer.echo(
            json.dumps(
                {
                    "schema_version": 1,
                    "provenance": "Trusted-source outcomes bound to saved GitHub jobs.",
                    "results": results,
                }
            )
        )
        return
    typer.echo(_render(results, markdown=format == "markdown"))


def _render_test_id(test_id: str, *, markdown: bool) -> str:
    cleaned = clean_text(test_id)
    # Keep ordinary spaces verbatim, but fold whitespace around tabs and newlines.
    text = re.sub(
        r"\s+", lambda m: m[0] if m[0].isprintable() else " ", cleaned
    ).strip()
    if not markdown:
        return text
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    delimiter = "`" * (longest + 1)
    # CommonMark trims one padding space at each end of a code span.
    if text.startswith("`") or text.endswith("`"):
        text = f" {text} "
    return f"{delimiter}{text}{delimiter}"


def _render(results: list[dict[str, Any]], *, markdown: bool) -> str:
    if not results:
        return "No imported test outcomes match these filters."

    def inline(value: object) -> str:
        return _inline(value, markdown=markdown)

    lines = ["Test outcomes are trusted-source assertions bound to saved GitHub jobs."]
    prefix = "- " if markdown else "  "
    for item in results:
        verdict = inline(item["verdict"].replace("_", " "))
        test_id = _render_test_id(item["test_id"], markdown=markdown)
        title = (
            f"{inline(item['repository'])} / {test_id}: "
            f"{verdict} ({inline(item['confidence'])})"
        )
        if markdown:
            lines.extend(["", f"## {title}", ""])
        else:
            lines.append(title)
        passes, failures = item["verified_passes"], item["verified_failures"]
        lines.append(
            f"{prefix}{failures} failed / {passes + failures} explicit outcomes"
        )
        lines.append(f"{prefix}{inline(item['explanation'])}")
        for reason, count in item["excluded"].items():
            lines.append(f"{prefix}Excluded {count}: {inline(reason)}")
        for evidence in item["evidence"]:
            url = github_source_url(evidence["job_url"])
            job = f"Job {inline(evidence['job_id'])}"
            if url:
                job = f"[{job}]({url})" if markdown else url
            lines.append(
                f"{prefix}{inline(evidence['outcome'])}: {job} "
                f"(attempt {inline(evidence['attempt'])})"
            )
    return "\n".join(lines)
