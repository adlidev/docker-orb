"""
docker-orb-inject — test utility for injecting log messages into running
Compose containers.

Writes directly to the container's PID 1 stdout fd via `docker exec` so the
message appears in the live log stream exactly like a real log line.

Usage:
  docker-orb-inject                                # interactive: pick container, loop for messages
  docker-orb-inject -n myapp -d api -m "ERROR: test error"
  docker-orb-inject -n myapp -c myapp-api-1 -m "WARN: test"
"""
from __future__ import annotations

import subprocess
import sys

import click


def _list_containers(project: str) -> list[tuple[str, str]]:
    """Return list of (container_name, service_name) tuples for a project."""
    result = subprocess.run(
        ["docker", "compose", "-p", project, "ps", "--all",
         "--format", "{{.Name}}\t{{.Service}}"],
        capture_output=True, text=True,
    )
    containers = []
    for line in result.stdout.strip().splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            containers.append((parts[0], parts[1]))
    return containers


def _resolve_container(project: str, service: str | None, container: str | None) -> str | None:
    """Resolve a specific container name from either a service name or direct container name."""
    if container:
        return container

    containers = _list_containers(project)
    if not containers:
        return None

    if service:
        matches = [c for c, s in containers if s == service]
        if not matches:
            click.echo(f"No containers found for service '{service}'.", err=True)
            return None
        # Pick the first one (could add round-robin later)
        return matches[0]

    return None


def _inject(container_name: str, message: str, prefix: str) -> bool:
    """Write a message to the container's stdout. Returns True on success."""
    full_message = f"{prefix}{message}" if prefix else message
    # Write to /proc/1/fd/1 — the main process's stdout fd — so it appears in `docker logs`
    result = subprocess.run(
        ["docker", "exec", container_name,
         "sh", "-c", f"echo '{full_message}' > /proc/1/fd/1"],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        click.echo(f"Inject failed: {result.stderr.strip()}", err=True)
        return False
    return True


@click.command(context_settings={"help_option_names": ["-h", "--help"]})
@click.option("-n", "--project", default=None,
              help="Docker Compose project name (default: current directory's compose project).")
@click.option("-d", "--service", default=None, metavar="NAME",
              help="Service name — a container from this service will be chosen.")
@click.option("-c", "--container", default=None, metavar="NAME",
              help="Exact container name to inject into.")
@click.option("-m", "--message", "messages", multiple=True, metavar="MSG",
              help="Message(s) to inject. Omit for interactive mode.")
@click.option("--prefix", default="[TEST] ", show_default=True,
              help="Prefix prepended to every injected message.")
@click.option("--no-prefix", is_flag=True,
              help="Suppress the prefix entirely.")
def main(
    project: str | None,
    service: str | None,
    container: str | None,
    messages: tuple[str, ...],
    prefix: str,
    no_prefix: bool,
) -> None:
    """
    Inject log messages into a running container for testing docker-orb
    filters/monitors.

    Messages are written to the container's stdout so they appear in the
    live log stream.

    \b
    Examples:
      docker-orb-inject                                    # fully interactive
      docker-orb-inject -d api -m "ERROR: test"
      docker-orb-inject -d worker -m "job failed" -m "OOM killed"
      docker-orb-inject -c myapp-api-1 --no-prefix -m "raw message"
    """
    from . import compose as k

    if no_prefix:
        prefix = ""

    # Resolve project
    if project is None:
        project = k.get_current_project()

    # If neither service nor container given, show a picker
    if not service and not container:
        containers = _list_containers(project)
        if not containers:
            click.echo(f"No containers found for project '{project}'.", err=True)
            sys.exit(1)

        click.echo(f"\nContainers in project '{project}':\n")
        for i, (cname, sname) in enumerate(containers):
            click.echo(f"  [{i}] {cname}  ({sname})")
        click.echo()

        choice = click.prompt("Select container number", type=int)
        if choice < 0 or choice >= len(containers):
            click.echo("Invalid choice.", err=True)
            sys.exit(1)
        container = containers[choice][0]

    # Resolve to a specific container name
    target_container = _resolve_container(project, service, container)
    if not target_container:
        click.echo("Could not resolve a target container.", err=True)
        sys.exit(1)

    click.echo(f"Injecting into container: {target_container}  (project: {project})")
    click.echo(f"Prefix: '{prefix}'\n")

    # One-shot mode
    if messages:
        for msg in messages:
            ok = _inject(target_container, msg, prefix)
            if ok:
                click.echo(f"  ✓ {prefix}{msg}")
        return

    # Interactive loop
    click.echo("Interactive mode — type a message and press Enter. Ctrl+C to quit.\n")
    while True:
        try:
            msg = click.prompt("Message")
            ok = _inject(target_container, msg, prefix)
            if ok:
                click.echo(f"  ✓ Injected")
        except (click.Abort, KeyboardInterrupt):
            click.echo("\nDone.")
            break
