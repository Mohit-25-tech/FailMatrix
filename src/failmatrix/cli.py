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

"""Command-line entry point for FailMatrix."""

import json
from importlib.metadata import version as package_version
from pathlib import Path
from typing import Annotated

import httpx
import typer

from failmatrix.attribution import attribute_failures
from failmatrix.comparison_cli import compare
from failmatrix.flaky_cli import flaky
from failmatrix.github import GitHubClient, GitHubError, github_token, parse_target
from failmatrix.grouping import group_failures
from failmatrix.history.cli import app as history_app
from failmatrix.history.cli import report_error
from failmatrix.history.models import HistoryError, project, repository_record
from failmatrix.history.storage import SQLiteStore
from failmatrix.reporting import build_report, render_text
from failmatrix.security import Redactor

app = typer.Typer(
    help="Collect GitHub Actions evidence for pull request CI diagnostics.",
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_show_locals=False,
)
app.add_typer(history_app, name="history")
app.command()(flaky)
app.command()(compare)


def _version_flag(enabled: bool) -> None:
    if enabled:
        version()
        raise typer.Exit()


@app.callback()
def main(
    show_version: Annotated[
        bool, typer.Option("--version", is_eager=True, callback=_version_flag)
    ] = False,
) -> None:
    """Expose FailMatrix commands as a command group."""


@app.command()
def version() -> None:
    """Show the installed FailMatrix version."""
    typer.echo(f"failmatrix {package_version('failmatrix')}")


@app.command()
def ingest(
    url: Annotated[
        str, typer.Argument(help="GitHub pull request or Actions workflow run URL.")
    ],
    json_output: Annotated[
        bool,
        typer.Option(
            "--json",
            help="Alias for --format json. Cannot be used with other formats.",
        ),
    ] = False,
    anonymous: Annotated[
        bool,
        typer.Option(
            "--anonymous", help="Ignore local credentials for public API reads."
        ),
    ] = False,
    report_format: Annotated[
        str | None,
        typer.Option(
            "--format", help="Report format: terminal (default), markdown, or json."
        ),
    ] = None,
    omit_logs: Annotated[
        bool,
        typer.Option(
            "--omit-logs",
            help="Omit embedded job log bodies from JSON output.",
        ),
    ] = False,
    save_history: Annotated[
        bool,
        typer.Option("--save-history", help="Save sanitized observations locally."),
    ] = False,
    allow_private_history: Annotated[
        bool, typer.Option("--allow-private-history", help="Allow non-public history.")
    ] = False,
    history_db: Annotated[
        Path | None, typer.Option("--history-db", help="Override the history database.")
    ] = None,
) -> None:
    """Collect workflow metadata and failed job logs without changing GitHub."""
    if not save_history and (allow_private_history or history_db is not None):
        raise typer.BadParameter("History options require --save-history.")
    if report_format is None:
        report_format = "json" if json_output else "terminal"
    elif report_format not in {"terminal", "markdown", "json"}:
        typer.echo(
            "Error: report format must be terminal, markdown, or json.", err=True
        )
        raise typer.Exit(1)
    elif json_output and report_format != "json":
        typer.echo(f"Error: --json conflicts with --format {report_format}.", err=True)
        raise typer.Exit(1)
    if omit_logs and report_format != "json":
        typer.echo("Error: --omit-logs requires --json or --format json.", err=True)
        raise typer.Exit(1)
    redactor = Redactor()
    repository = None
    history_error = None
    try:
        target = parse_target(url)
        token = None if anonymous else github_token()
        redactor = Redactor(token)
        with httpx.Client(timeout=10) as http:
            github = GitHubClient(http, token)
            if save_history:
                try:
                    repository = repository_record(
                        github.repository_metadata(target),
                        redactor,
                        allow_private_history,
                    )
                except GitHubError:
                    history_error = HistoryError(
                        "Could not verify repository visibility."
                    )
                except HistoryError as error:
                    history_error = error
            evidence = github.collect(target)
            grouping, classifications = group_failures(evidence)
            attribution = attribute_failures(evidence, grouping, github)
    except GitHubError as error:
        typer.echo(f"Error: {redactor.text(str(error))}", err=True)
        raise typer.Exit(1) from None

    report = build_report(
        evidence,
        grouping,
        classifications,
        attribution,
        redactor,
        include_logs=report_format == "json" and not omit_logs,
    )
    if report_format == "json":
        typer.echo(json.dumps(report, ensure_ascii=True))
    else:
        typer.echo(render_text(report, markdown=report_format == "markdown"))
        if report_format == "terminal":
            for note in report["notes"]:
                typer.echo(" ".join(note.split()), err=True)
    if history_error is not None:
        report_error(history_error)
    if repository is not None:
        try:
            records = tuple(project(evidence, classifications, redactor))
            SQLiteStore(history_db).save(repository, records)
        except HistoryError as error:
            report_error(error)
