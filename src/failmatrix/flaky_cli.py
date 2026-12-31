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
from pathlib import Path
from typing import Annotated

import typer

from failmatrix.flaky import detect
from failmatrix.history.cli import _date, report_error
from failmatrix.history.models import HistoryError
from failmatrix.history.storage import SQLiteStore


def flaky(
    db: Annotated[Path | None, typer.Option(help="Local history database.")] = None,
    repo: Annotated[str | None, typer.Option(help="Repository OWNER/REPO.")] = None,
    workflow: Annotated[str | None, typer.Option(help="Exact workflow path.")] = None,
    test: Annotated[str | None, typer.Option(help="Exact test identity.")] = None,
    since: Annotated[str | None, typer.Option(help="Inclusive UTC date.")] = None,
    until: Annotated[str | None, typer.Option(help="Exclusive UTC date.")] = None,
    format: Annotated[
        str, typer.Option(help="Output format: terminal or json.")
    ] = "terminal",
) -> None:
    """Compare explicit historical test outcomes offline."""
    if format not in {"terminal", "json"}:
        raise typer.BadParameter("Use terminal or json.", param_hint="--format")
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
    if not results:
        typer.echo("No imported test outcomes match these filters.")
        return
    typer.echo(
        "Test outcomes are trusted-source assertions bound to saved GitHub jobs."
    )
    for item in results:
        typer.echo(
            f"{item['repository']} / {item['test_id']}: "
            f"{item['verdict'].replace('_', ' ')} ({item['confidence']})"
        )
        passes, failures = item["verified_passes"], item["verified_failures"]
        typer.echo(f"  {failures} failed / {passes + failures} explicit outcomes")
        typer.echo(f"  {item['explanation']}")
        for reason, count in item["excluded"].items():
            typer.echo(f"  Excluded {count}: {reason}")
        for evidence in item["evidence"]:
            typer.echo(
                f"  {evidence['outcome']}: {evidence['job_url']} "
                f"(attempt {evidence['attempt']})"
            )
