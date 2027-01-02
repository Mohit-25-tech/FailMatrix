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

"""Offline history commands."""

import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated

import typer

from failmatrix.history.models import HistoryError
from failmatrix.history.storage import SQLiteStore
from failmatrix.history.test_results import read_manifest

app = typer.Typer(
    help="Query and manage saved CI history.", invoke_without_command=True
)
_DB_HELP = "Put --db before the subcommand, as in failmatrix history --db PATH status."


def _date(value: str, option: str) -> int:
    try:
        day = date.fromisoformat(value)
        if day.isoformat() == value:
            return int(
                datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp() * 1000
            )
    except ValueError:
        pass
    raise typer.BadParameter("Use YYYY-MM-DD (UTC).", param_hint=option) from None


def _display_date(value: int | None) -> str | None:
    if value is None:
        return None
    return datetime.fromtimestamp(value / 1000, UTC).isoformat().replace("+00:00", "Z")


def report_error(error: HistoryError) -> None:
    typer.echo(f"History: {error}", err=True)
    raise typer.Exit(1)


def _require_initialized(store: SQLiteStore) -> None:
    if store.status() is None:
        raise HistoryError("Run history init or ingest --save-history first.")


@app.callback()
def history(
    ctx: typer.Context,
    db: Annotated[Path | None, typer.Option(help="Local history database.")] = None,
    repo: Annotated[str | None, typer.Option(help="Filter by OWNER/REPO.")] = None,
    category: Annotated[str | None, typer.Option(help="Filter by category.")] = None,
    since: Annotated[str | None, typer.Option(help="Inclusive UTC date.")] = None,
    until: Annotated[str | None, typer.Option(help="Exclusive UTC date.")] = None,
    format: Annotated[
        str, typer.Option(help="Output format: terminal or json.")
    ] = "terminal",
    limit: Annotated[
        int | None,
        typer.Option(help="Maximum aggregated rows to return (positive)."),
    ] = None,
) -> None:
    store = SQLiteStore(db)
    ctx.obj = store
    if ctx.invoked_subcommand:
        if any(value is not None for value in (repo, category, since, until, limit)):
            raise typer.BadParameter("History filters apply only to the history query.")
        if format != "terminal":
            raise typer.BadParameter("--format applies only to the history query.")
        return
    if limit is not None and limit < 1:
        raise typer.BadParameter(
            "Use a positive integer.", param_hint="--limit"
        )
    if format not in {"terminal", "json"}:
        raise typer.BadParameter("Use terminal or json.", param_hint="--format")
    start = _date(since, "--since") if since is not None else None
    end = _date(until, "--until") if until is not None else None
    if start is not None and end is not None and start >= end:
        raise typer.BadParameter("--until must follow --since.")
    try:
        _require_initialized(store)
        rows = store.query(repo=repo, category=category, since=start, until=end, limit=limit)
    except HistoryError as error:
        report_error(error)
        return
    for row in rows:
        for key in ("first_seen", "last_seen"):
            row[key] = _display_date(row[key])
    if format == "json":
        typer.echo(json.dumps({"schema_version": 1, "failures": rows}))
    elif not rows:
        typer.echo("No saved failures match these filters.")
    else:
        for row in rows:
            typer.echo(
                f"{row['repository']} [v{row['fingerprint_version']}] "
                f"{row['category']} {row['fingerprint']}: "
                f"{row['occurrence_count']} occurrence(s), {row['run_count']} run(s) "
                f"({row['first_seen'] or 'unknown'} to {row['last_seen'] or 'unknown'})"
            )


@app.command(epilog=_DB_HELP)
def init(ctx: typer.Context) -> None:
    """Create or upgrade a history database."""
    try:
        ctx.obj.initialize()
    except HistoryError as error:
        report_error(error)
    typer.echo("History database ready.")


@app.command(epilog=_DB_HELP)
def status(ctx: typer.Context) -> None:
    """Inspect the schema without creating a database."""
    try:
        version = ctx.obj.status(verify_tables=True)
    except HistoryError as error:
        report_error(error)
        return
    typer.echo(
        "History is not initialized."
        if version is None
        else f"History schema {version}."
    )


@app.command("import-test-results", epilog=_DB_HELP)
def import_test_results(
    ctx: typer.Context,
    manifest: Annotated[
        Path, typer.Argument(help="Local JSON manifest or JUnit metadata.")
    ],
    trust_source: Annotated[
        bool,
        typer.Option(
            "--trust-source", help="Confirm this report's producer is trusted."
        ),
    ] = False,
    allow_private_history: Annotated[
        bool, typer.Option("--allow-private-history", help="Allow non-public results.")
    ] = False,
    junit: Annotated[
        Path | None, typer.Option(help="Local JUnit XML with explicit test identities.")
    ] = None,
) -> None:
    """Import explicit outcomes for a saved GitHub job."""
    if not trust_source:
        raise typer.BadParameter(
            "Use --trust-source after verifying the report producer."
        )
    try:
        data = read_manifest(manifest, junit=junit)
        ctx.obj.import_test_results(data, allow_private=allow_private_history)
    except HistoryError as error:
        report_error(error)
    typer.echo("Test results imported.")


@app.command(epilog=_DB_HELP)
def prune(
    ctx: typer.Context,
    before: Annotated[
        str, typer.Option(help="Drop dated records before this UTC date.")
    ],
    confirm: Annotated[bool, typer.Option(help="Apply the deletion.")] = False,
    dry_run: Annotated[
        bool, typer.Option(help="Preview deletion only (default).")
    ] = False,
) -> None:
    """Preview or delete old dated records, keeping undated evidence."""
    if confirm and dry_run:
        raise typer.BadParameter("--confirm conflicts with --dry-run.")
    cutoff = _date(before, "--before")
    try:
        _require_initialized(ctx.obj)
        totals = ctx.obj.prune(cutoff, dry_run=not confirm)
    except HistoryError as error:
        report_error(error)
        return
    typer.echo(("Deleted: " if confirm else "Would delete: ") + json.dumps(totals))


@app.command(epilog=_DB_HELP)
def forget(
    ctx: typer.Context,
    repo: Annotated[str | None, typer.Argument(help="Repository OWNER/REPO.")] = None,
    repo_id: Annotated[int | None, typer.Option(min=1, max=2**63 - 1)] = None,
    confirm: Annotated[bool, typer.Option(help="Confirm deletion.")] = False,
) -> None:
    """Delete all history for one repository."""
    if (repo is None) == (repo_id is None):
        raise typer.BadParameter("Supply a repository name or --repo-id.")
    if not confirm:
        raise typer.BadParameter("Pass --confirm to delete repository history.")
    try:
        _require_initialized(ctx.obj)
        count = (
            ctx.obj.forget_id(repo_id) if repo_id is not None else ctx.obj.forget(repo)
        )
    except HistoryError as error:
        report_error(error)
        return
    typer.echo(f"Deleted history for {count} repository record(s).")
