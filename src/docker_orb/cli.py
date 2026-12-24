"""
CLI entry point for docker-orb.

If enough arguments are provided to fully specify a session, the viewer
launches directly. Otherwise (or with --wizard), the interactive wizard runs.
"""
from __future__ import annotations

import subprocess
import sys
from typing import NoReturn

import click

from .models import HealthConfig, LogMode, SessionConfig


@click.command(context_settings={"help_option_names": ["-h", "--help"]})
@click.option("-n", "--project", default=None,
              help="Docker Compose project name (default: current directory's compose project).")
@click.option("-p", "--container", "containers", multiple=True, metavar="NAME",
              help="Service name to watch. Repeatable. Use multiple times for multiple services.")
@click.option("--all-containers", "all_containers", is_flag=True,
              help="Watch all services in the project.")
@click.option("--stream", "mode", flag_value="stream", default=True,
              help="Live tail mode (default).")
@click.option("--dump", "mode", flag_value="dump",
              help="Fetch existing logs and exit. No live stream.")
@click.option("--tail", type=int, default=None, metavar="N",
              help="(Dump mode) Last N lines to fetch.")
@click.option("--since", default=None, metavar="DURATION",
              help="(Dump mode) Fetch logs from this far back, e.g. 1h, 30m.")
@click.option("-c", "--config", "config_name", default=None, metavar="NAME",
              help="Load a saved config by name (scoped to project).")
@click.option("--save-config", default=None, metavar="NAME",
              help="Save this session's config under NAME before launching.")
@click.option("-f", "--filter", "filters", multiple=True, metavar="PATTERN",
              help="Hide lines matching PATTERN. Repeatable. Use /regex/ for regex.")
@click.option("-H", "--highlight", "highlights", multiple=True, metavar="PATTERN",
              help="Highlight lines matching PATTERN. Repeatable.")
@click.option("-m", "--monitor", "monitors", multiple=True, metavar="PATTERN",
              help="(Stream mode) Collect matching lines in monitor panel. Repeatable.")
@click.option("--health", is_flag=True,
              help="(Stream mode) Enable container health monitoring panel.")
@click.option("--health-interval", type=int, default=5, show_default=True, metavar="MINUTES",
              help="Container health check interval in minutes (min 1).")
@click.option("--health-restart-threshold", type=int, default=1, show_default=True,
              metavar="N", hidden=True,
              help="Show containers in health panel when restart delta >= N (default 1).")
@click.option("--wizard", is_flag=True,
              help="Force the interactive setup wizard even if all args are provided.")
def main(
    project: str | None,
    containers: tuple[str, ...],
    all_containers: bool,
    mode: str,
    tail: int | None,
    since: str | None,
    config_name: str | None,
    save_config: str | None,
    filters: tuple[str, ...],
    highlights: tuple[str, ...],
    monitors: tuple[str, ...],
    health: bool,
    health_interval: int,
    health_restart_threshold: int,
    wizard: bool,
) -> None:
    """
    docker-orb — Interactive Docker Compose log viewer.

    Run with no arguments to launch the setup wizard.
    Provide --project and --container flags to skip the wizard.

    \b
    Examples:
      docker-orb                                    # wizard
      docker-orb -n myapp -p api -p worker --stream
      docker-orb -n myapp --all-containers --dump --tail 500
      docker-orb -n myapp -p worker -f DEBUG -H ERROR --health
    """
    from . import compose as k
    from .config import (
        ConfigFileError,
        PatternError,
        add_to_saved_strings,
        compile_patterns,
        load_session_config,
        parse_string_input,
        save_session_config,
    )

    # ── Resolve project ────────────────────────────────────────────────────
    if project is None:
        try:
            project = k.get_current_project()
        except (OSError, subprocess.CalledProcessError) as exc:
            _fail(f"Could not list projects: {k.describe_error(exc)}")

    # ── Decide: wizard or direct launch ─────────────────────────────────────
    needs_wizard = wizard or (not containers and not all_containers and not config_name)
    if needs_wizard:
        _run_wizard(project)
        return

    # ── Load saved config (pre-fill) ─────────────────────────────────────────
    session: SessionConfig | None = None
    if config_name:
        try:
            session = load_session_config(project, config_name)
        except ConfigFileError as exc:
            _fail(str(exc))
        if session is None:
            click.echo(f"No saved config '{config_name}' found for project '{project}'.",
                       err=True)
            sys.exit(1)

    # ── Build / override SessionConfig ───────────────────────────────────────
    # CLI flags override anything from the loaded config
    if session is None:
        session = SessionConfig(project=project, services=[])

    if containers:
        session.services = list(containers)
    elif all_containers:
        try:
            session.services = [svc.name for svc in k.get_services(project)]
        except (OSError, subprocess.CalledProcessError) as exc:
            _fail(f"Could not list services: {k.describe_error(exc)}")

    session.mode = LogMode(mode)
    if tail is not None:
        session.tail = tail
    if since is not None:
        session.since = since

    # Merge CLI strings with any loaded-config strings
    def _merge(existing: list[str], incoming: tuple[str, ...]) -> list[str]:
        extra: list[str] = []
        for raw in incoming:
            extra.extend(parse_string_input(raw))
        return existing + [s for s in extra if s not in existing]

    session.filters    = _merge(session.filters,    filters)
    session.highlights = _merge(session.highlights, highlights)
    session.monitors   = _merge(session.monitors,   monitors)

    if health:
        session.health.enabled = True
    session.health.interval_minutes = max(1, health_interval)
    session.health.restart_threshold = health_restart_threshold

    # ── Validate ─────────────────────────────────────────────────────────────
    if not session.services:
        click.echo("No services specified. Use --container NAME or --all-containers.", err=True)
        sys.exit(1)

    try:
        compile_patterns(session.filters + session.highlights + session.monitors)
    except PatternError as exc:
        _fail(str(exc))

    # ── Optionally save config ────────────────────────────────────────────────
    if save_config:
        session.name = save_config
        save_session_config(session)
        click.echo(f"Config saved as '{save_config}' for project '{project}'.")

    # ── Launch viewer ─────────────────────────────────────────────────────────
    _run_viewer(session)


def _fail(message: str) -> NoReturn:
    click.echo(message, err=True)
    sys.exit(1)


def _run_wizard(project: str) -> None:
    from .wizard.app import WizardApp
    app = WizardApp(initial_project=project)
    result = app.run()
    if result is None:
        # User cancelled
        sys.exit(0)
    _run_viewer(result)


def _run_viewer(config: SessionConfig) -> None:
    from .viewer.app import ViewerApp
    app = ViewerApp(config=config)
    app.run()
