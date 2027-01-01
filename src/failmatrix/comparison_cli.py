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

"""CLI entry point for read-only cross-PR comparison."""

import json
from pathlib import Path
from typing import Annotated

import httpx
import typer

from failmatrix.comparison import MAX_PRS
from failmatrix.comparison import compare as build_comparison
from failmatrix.comparison_collection import collect
from failmatrix.comparison_reporting import render
from failmatrix.github import GitHubClient, GitHubError, github_token, parse_target
from failmatrix.history.cli import _date
from failmatrix.history.models import HistoryError, repository_record
from failmatrix.history.storage import SQLiteStore
from failmatrix.security import Redactor


def compare(
    repo: Annotated[str, typer.Option(help="GitHub repository OWNER/REPO.")],
    pr: Annotated[
        list[int] | None, typer.Option(help="A PR number. Repeat to select peers.")
    ] = None,
    discover: Annotated[
        bool, typer.Option(help="Select recent pull requests.")
    ] = False,
    state: Annotated[
        str | None,
        typer.Option(
            help="Filter --discover by PR state (open, closed, or all).",
            show_default="all",
        ),
    ] = None,
    limit: Annotated[int | None, typer.Option(min=2, max=MAX_PRS)] = None,
    offline: Annotated[
        bool, typer.Option(help="Read saved history without GitHub calls.")
    ] = False,
    db: Annotated[Path | None, typer.Option(help="Local history database.")] = None,
    save_history: Annotated[
        bool, typer.Option(help="Save verified comparison metadata.")
    ] = False,
    require_save: Annotated[
        bool,
        typer.Option(help="Exit with status 1 if a requested history write fails."),
    ] = False,
    allow_private_history: Annotated[
        bool, typer.Option(help="Allow non-public evidence.")
    ] = False,
    anonymous: Annotated[bool, typer.Option(help="Ignore GitHub credentials.")] = False,
    since: Annotated[str | None, typer.Option(help="Inclusive UTC job date.")] = None,
    until: Annotated[str | None, typer.Option(help="Exclusive UTC job date.")] = None,
    format: Annotated[
        str, typer.Option(help="Output format: terminal, markdown, or json.")
    ] = "terminal",
) -> None:
    """Compare failure signatures across PR revisions in a single repository."""
    if state is None:
        state = "all"
    elif offline:
        raise typer.BadParameter("--state cannot be used with --offline.")
    elif not discover:
        raise typer.BadParameter("--state requires --discover.")
    elif state not in {"open", "closed", "all"}:
        raise typer.BadParameter("Use open, closed, or all.", param_hint="--state")
    selected = sorted(set(pr or []))
    if discover == bool(selected):
        raise typer.BadParameter("Select PRs with --pr or use --discover.")
    if selected and (
        not 2 <= len(selected) <= MAX_PRS
        or any(not 0 < number < 2**63 for number in selected)
    ):
        raise typer.BadParameter("Select two to ten distinct positive PR numbers.")
    if limit is not None and not discover:
        raise typer.BadParameter("--limit requires --discover.")
    if require_save and not save_history:
        raise typer.BadParameter("--require-save requires --save-history.")
    if offline and (save_history or anonymous):
        raise typer.BadParameter(
            "--offline opens history read-only and uses no credentials."
        )
    if format not in {"terminal", "markdown", "json"}:
        raise typer.BadParameter(
            "Use terminal, markdown, or json.", param_hint="--format"
        )
    start = _date(since, "--since") if since is not None else None
    end = _date(until, "--until") if until is not None else None
    if start is not None and end is not None and start >= end:
        raise typer.BadParameter("--until must follow --since.")
    try:
        target = parse_target(f"https://github.com/{repo}/pull/1")
        if target.repository != repo:
            raise GitHubError("Invalid repository.")
    except GitHubError:
        typer.echo("Error: Use --repo OWNER/REPO.", err=True)
        raise typer.Exit(1) from None
    redactor = Redactor()
    store = SQLiteStore(db)
    notes: list[str] = []
    save_errors: list[str] = []
    try:
        if offline:
            repository = store.comparison_repository(repo, allow_private_history)
            if repository is None:
                raise HistoryError("No saved history for this repository.")
            if store.status() != 3:
                raise HistoryError(
                    "Run history init to migrate the database for compare."
                )
            revisions, rows, capped = store.comparison_rows(
                repository, selected, limit or (len(selected) if selected else 5)
            )
            if not selected:
                selected = sorted(item.number for item in revisions)
            if capped:
                notes.append("Observation limit reached. Narrow the PR selection.")
        else:
            token = None if anonymous else github_token()
            redactor = Redactor(token)
            with httpx.Client(timeout=10) as http:
                api = GitHubClient(http, token)
                repository = repository_record(
                    api.repository_metadata(target), redactor, allow_private_history
                )
                if (
                    parse_target(
                        f"https://github.com/{repository.slug}/pull/1"
                    ).repository
                    != repository.slug
                ):
                    raise GitHubError("GitHub returned an invalid repository name.")
                if discover:
                    try:
                        selected = sorted(
                            api.pull_requests(repository.slug, limit or 5, state=state)
                        )
                    except GitHubError as error:
                        notes.append(f"PR discovery: {error}")
                revisions, rows, collection_notes = collect(
                    api,
                    repository,
                    selected,
                    store,
                    redactor,
                    save=save_history,
                    save_errors=save_errors,
                )
                notes.extend(collection_notes)
    except (GitHubError, HistoryError) as error:
        typer.echo(f"Error: {redactor.text(str(error))}", err=True)
        raise typer.Exit(1) from None
    if len(selected) < 2:
        notes.append("Fewer than two PRs were available for comparison.")
    report = redactor.data(
        build_comparison(
            repository,
            selected,
            revisions,
            rows,
            notes,
            since=start,
            until=end,
            offline=offline,
        )
    )
    typer.echo(
        json.dumps(report, ensure_ascii=True)
        if format == "json"
        else render(report, markdown=format == "markdown")
    )
    for message in save_errors:
        typer.echo(redactor.text(message), err=True)
    if require_save and save_errors:
        raise typer.Exit(1)
