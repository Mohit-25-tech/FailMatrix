"""Offline history commands."""

import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated

import typer

from failmatrix.history.models import HistoryError
from failmatrix.history.storage import SQLiteStore

app = typer.Typer(
    help="Query and manage saved CI history.", invoke_without_command=True
)


def _date(value: str) -> int:
    try:
        day = date.fromisoformat(value)
        if day.isoformat() == value:
            return int(
                datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp() * 1000
            )
    except ValueError:
        pass
    raise typer.BadParameter("Use YYYY-MM-DD (UTC).") from None


def _display_date(value: int | None) -> str | None:
    if value is None:
        return None
    return datetime.fromtimestamp(value / 1000, UTC).isoformat().replace("+00:00", "Z")


def report_error(error: HistoryError) -> None:
    typer.echo(f"History: {error}", err=True)
    raise typer.Exit(1)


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
) -> None:
    store = SQLiteStore(db)
    ctx.obj = store
    if ctx.invoked_subcommand:
        if any(value is not None for value in (repo, category, since, until)):
            raise typer.BadParameter("History filters apply only to the history query.")
        if format != "terminal":
            raise typer.BadParameter("--format applies only to the history query.")
        return
    if format not in {"terminal", "json"}:
        raise typer.BadParameter("Use terminal or json.", param_hint="--format")
    start = _date(since) if since is not None else None
    end = _date(until) if until is not None else None
    if start is not None and end is not None and start >= end:
        raise typer.BadParameter("--until must follow --since.")
    try:
        if store.status() is None:
            raise HistoryError("Run history init or ingest --save-history first.")
        rows = store.query(repo=repo, category=category, since=start, until=end)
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


@app.command()
def init(ctx: typer.Context) -> None:
    """Create or upgrade a history database."""
    try:
        ctx.obj.initialize()
    except HistoryError as error:
        report_error(error)
    typer.echo("History database ready.")


@app.command()
def status(ctx: typer.Context) -> None:
    """Inspect the schema without creating a database."""
    try:
        version = ctx.obj.status()
    except HistoryError as error:
        report_error(error)
        return
    typer.echo(
        "History is not initialized."
        if version is None
        else f"History schema {version}."
    )


@app.command()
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
    cutoff = _date(before)
    try:
        if ctx.obj.status() is None:
            raise HistoryError("Run history init or ingest --save-history first.")
        totals = ctx.obj.prune(cutoff, dry_run=not confirm)
    except HistoryError as error:
        report_error(error)
        return
    typer.echo(("Deleted: " if confirm else "Would delete: ") + json.dumps(totals))


@app.command()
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
        if ctx.obj.status() is None:
            raise HistoryError("Run history init or ingest --save-history first.")
        count = (
            ctx.obj.forget_id(repo_id) if repo_id is not None else ctx.obj.forget(repo)
        )
    except HistoryError as error:
        report_error(error)
        return
    typer.echo(f"Deleted history for {count} repository record(s).")
