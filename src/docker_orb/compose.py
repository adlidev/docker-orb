"""
Docker Compose abstraction layer.

All interaction goes through this module via subprocess calls to the user's
existing `docker` CLI (Compose v2, i.e. `docker compose ...`) — inheriting
their Docker context/auth. No Python Docker SDK dependency, same philosophy
as kube-orb's kubectl.py: shell out, parse JSON, keep the rest of the app
ignorant of the underlying tool.

Log streaming uses `docker logs -f --timestamps <container>` per container
rather than a single multiplexed `docker compose logs -f`. Functionally this
is the same data `docker compose logs` streams (compose containers are
ordinary Docker containers carrying `com.docker.compose.*` labels) but
keeping one subprocess per container mirrors kube-orb's per-pod architecture
exactly, so the merge/color/filter machinery in viewer/ needed no changes.

NOTE: --since handling is carried over from kube-orb. The default ("1s") and
durations like "1h" have been checked against a live Docker daemon.
"""
from __future__ import annotations

import asyncio
import json
import re
import subprocess
from collections.abc import AsyncIterator
from datetime import datetime, timezone

from .models import Service, LogLine, Container, ContainerStatus


# ─── Helpers ─────────────────────────────────────────────────────────────────

def _run(args: list[str], check: bool = True) -> str:
    """Run a `docker` command, return stdout as str. Raises on non-zero exit."""
    result = subprocess.run(
        ["docker", *args],
        capture_output=True,
        text=True,
        check=check,
    )
    return result.stdout.strip()


def describe_error(exc: BaseException) -> str:
    """A one-line reason to show the user for a failed `docker` call."""
    if isinstance(exc, FileNotFoundError):
        return "the `docker` command was not found on your PATH"
    if isinstance(exc, subprocess.CalledProcessError):
        detail = (exc.stderr or "").strip()
        return detail.splitlines()[-1] if detail else f"`docker` exited with status {exc.returncode}"
    return str(exc) or type(exc).__name__


def _run_json_lines(args: list[str]) -> list[dict]:
    """
    Run a docker/compose command that emits `--format json` output and parse
    it. Compose has shipped two shapes for this over the years: a single
    JSON array, or newline-delimited JSON objects (one per line). Handle
    both rather than pinning to one Compose version.
    """
    out = _run(args)
    if not out:
        return []
    try:
        parsed = json.loads(out)
        return parsed if isinstance(parsed, list) else [parsed]
    except json.JSONDecodeError:
        pass
    items = []
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        items.append(json.loads(line))
    return items


# docker logs --timestamps prefixes each line with an RFC3339Nano timestamp
# (up to 9 fractional-second digits) and a space, e.g.
# "2026-07-08T12:34:56.789012345Z log line content here".
_TIMESTAMP_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:\d{2}) "
)


def _split_timestamp(raw: str) -> tuple[datetime | None, str]:
    """
    Split a `docker logs --timestamps` line into (parsed timestamp, content).
    Returns (None, raw) unchanged if the line doesn't start with a
    recognizable timestamp (defensive — should always match in practice).
    """
    m = _TIMESTAMP_RE.match(raw)
    if not m:
        return None, raw
    base, frac, tz = m.groups()
    # datetime.fromisoformat only accepts up to microsecond (6-digit)
    # precision on Python 3.10/3.11; truncate rather than pad-and-fail.
    frac = (frac or "").ljust(6, "0")[:6]
    tz = "+00:00" if tz == "Z" else tz
    try:
        timestamp = datetime.fromisoformat(f"{base}.{frac}{tz}")
    except ValueError:
        return None, raw
    return timestamp, raw[m.end():]


# Docker stores a line longer than this many bytes in pieces, and with
# --timestamps prefixes every piece, not just the first.
_DOCKER_CHUNK = 16 * 1024
_CHUNK_TIMESTAMP_RE = re.compile(rb"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d) ")


def _drop_chunk_timestamps(raw: bytes) -> bytes:
    """Remove the timestamps docker inserts in the middle of a very long line."""
    first = _CHUNK_TIMESTAMP_RE.match(raw)
    if first is None or len(raw) - first.end() <= _DOCKER_CHUNK:
        return raw
    pieces = [first.group()]
    start = first.end()
    while start < len(raw):
        end = start + _DOCKER_CHUNK
        pieces.append(raw[start:end])
        extra = _CHUNK_TIMESTAMP_RE.match(raw, end)
        start = extra.end() if extra else end
    return b"".join(pieces)


# A --since value that is empty/zero in every unit ("0", "0s", "0h", ...).
_ZERO_SINCE_RE = re.compile(r"^0+(?:\.0+)?(ns|us|µs|ms|s|m|h)?$")


def _normalize_since(since: str | None) -> str:
    """
    Without a meaningful --since bound, `docker logs -f` dumps a container's
    entire buffered history before it starts following. For a live stream
    that means replaying everything the container has ever logged instead
    of only new lines. Substitute a tiny positive duration for None/empty/
    zero so the default (and a user typing a literal "0") gets "only new
    lines" behavior instead of an unbounded history dump — same defensive
    trick kube-orb uses for kubectl.
    """
    if not since or _ZERO_SINCE_RE.match(since.strip()):
        return "1s"
    return since


def wants_backfill(since: str | None) -> bool:
    """
    True if `since` represents a genuine, non-trivial look-back window —
    i.e. whether the caller should expect (and handle) a historical
    backfill burst. Mirrors _normalize_since()'s zero-detection.
    """
    return bool(since) and not _ZERO_SINCE_RE.match(since.strip())


# ─── Context / project ───────────────────────────────────────────────────────

def get_current_project() -> str:
    """
    Return the Compose project name for the current working directory, the
    way `docker compose` itself would resolve it (COMPOSE_PROJECT_NAME env
    var, `name:` in the compose file, or the containing directory name).
    Falls back to the first running project, then 'default', if the cwd
    isn't a compose project.
    """
    try:
        data = json.loads(_run(["compose", "config", "--format", "json"]))
        name = data.get("name")
        if name:
            return name
    except (subprocess.CalledProcessError, json.JSONDecodeError):
        pass
    projects = get_projects()
    return projects[0] if projects else "default"


def get_projects() -> list[str]:
    """Return names of all Compose projects Docker currently knows about."""
    items = _run_json_lines(["compose", "ls", "--all", "--format", "json"])
    return [item["Name"] for item in items if item.get("Name")]


# ─── Services / containers ────────────────────────────────────────────────────

def _list_containers(project: str) -> list[dict]:
    """Raw `docker compose ps` rows for every container in a project."""
    return _run_json_lines([
        "compose", "-p", project, "ps", "--all", "--format", "json",
    ])


def get_services(project: str) -> list[Service]:
    """
    Return services in the project, each with the count of containers
    currently backing it (a service may have 0 if it isn't running, or
    more than 1 if scaled).
    """
    rows = _list_containers(project)
    counts: dict[str, int] = {}
    for row in rows:
        name = row.get("Service")
        if name:
            counts[name] = counts.get(name, 0) + 1

    # Include services defined in the compose file even if currently
    # stopped (0 containers), so they're still selectable in the wizard.
    try:
        defined = json.loads(_run(["compose", "-p", project, "config", "--format", "json"]))
        for name in defined.get("services", {}):
            counts.setdefault(name, 0)
    except (subprocess.CalledProcessError, json.JSONDecodeError):
        pass

    services = [
        Service(name=name, project=project, container_count=count)
        for name, count in counts.items()
    ]
    return sorted(services, key=lambda s: s.name)


def get_containers_for_service(project: str, service: Service) -> list[Container]:
    """Return containers currently backing a single service."""
    return get_containers_for_services(project, [service])


def get_containers_for_services(project: str, services: list[Service]) -> list[Container]:
    """Return all containers across a list of services."""
    if not services:
        return []
    wanted = {s.name for s in services}
    containers: list[Container] = []
    for row in _list_containers(project):
        service_name = row.get("Service")
        if service_name not in wanted:
            continue
        containers.append(Container(
            name=row.get("Name", ""),
            project=project,
            service=service_name,
            phase=_state_to_phase(row.get("State", "")),
            restart_count=0,   # not exposed by `ps`; see get_container_statuses
            ready=(row.get("State") == "running" and row.get("Health", "") in ("", "healthy")),
        ))
    return containers


def _state_to_phase(state: str) -> str:
    """Map Docker's lowercase container State to a k8s-style Title Case phase."""
    return {
        "running": "Running",
        "exited": "Exited",
        "restarting": "Restarting",
        "paused": "Paused",
        "created": "Created",
        "dead": "Dead",
        "removing": "Removing",
    }.get(state, state.title() or "Unknown")


# ─── Container health polling ─────────────────────────────────────────────────

def get_container_statuses(project: str, container_names: list[str]) -> list[ContainerStatus]:
    """
    Poll current health for a specific list of container names via
    `docker inspect` (batched into a single call). Used by the health panel
    on its interval. Unlike `docker compose ps`, inspect exposes the exact
    RestartCount and StartedAt Docker tracks natively per container.
    """
    if not container_names:
        return []

    try:
        raw = _run(["inspect", *container_names])
        items = json.loads(raw) if raw else []
    except subprocess.CalledProcessError as exc:
        # `docker inspect` still prints JSON for the containers it *did*
        # find on stdout even when one name doesn't exist; fall back to that.
        try:
            items = json.loads(exc.stdout) if exc.stdout else []
        except (json.JSONDecodeError, TypeError):
            return []

    statuses = []
    for item in items:
        name = item.get("Name", "").lstrip("/")
        state = item.get("State", {})
        phase = _state_to_phase(state.get("Status", ""))
        health = state.get("Health", {}).get("Status")
        ready = state.get("Running", False) and health in (None, "healthy")
        restarts = item.get("RestartCount", 0)

        started_at = state.get("StartedAt")
        age = 0.0
        if started_at:
            try:
                start = datetime.fromisoformat(started_at.replace("Z", "+00:00"))
                age = (datetime.now(start.tzinfo) - start).total_seconds()
            except ValueError:
                pass

        labels = item.get("Config", {}).get("Labels", {}) or {}
        service = labels.get("com.docker.compose.service", name)

        statuses.append(ContainerStatus(
            name=name,
            service=service,
            phase=phase,
            restart_count=restarts,
            ready=ready,
            age_seconds=age,
        ))

    return statuses


# ─── Log streaming ─────────────────────────────────────────────────────────────

class LogStreamError(RuntimeError):
    """The log command failed. `lines` is what it returned before failing."""

    def __init__(self, reason: str, lines: list[LogLine] | None = None) -> None:
        super().__init__(reason)
        self.lines = lines or []


def _failure_reason(untimed: list[LogLine], returncode: int) -> str:
    text = " ".join(l.content.strip() for l in untimed[-3:]).strip()
    return text or f"`docker logs` exited with status {returncode}"


async def _iter_lines(stream: asyncio.StreamReader) -> AsyncIterator[bytes]:
    """
    Yield newline-terminated lines of any length. StreamReader.readline()
    raises once a line passes its 64 KB limit, which one large JSON log
    entry is enough to do.
    """
    pending = bytearray()
    while chunk := await stream.read(65536):
        first, *rest = chunk.split(b"\n")
        pending += first
        for part in rest:
            yield bytes(pending)
            pending = bytearray(part)
    if pending:
        yield bytes(pending)


async def stream_logs(
    container_name: str,
    project: str,
    since: str | None = None,
    tail: int | None = None,
    resume_after: datetime | None = None,
) -> AsyncIterator[LogLine]:
    """
    Async generator yielding LogLine objects from a single container.
    Runs `docker logs -f --timestamps <container>` in a subprocess, reads
    lines as they arrive. Caller should run one coroutine per container and
    merge with asyncio — same pattern as kube-orb's per-pod streaming.

    Requests --timestamps so each LogLine gets a real log_timestamp (see
    models.LogLine) — used to interleave a backfill burst across containers
    correctly. The timestamp is parsed and stripped back out of `content`,
    so displayed/matched text is identical to what --timestamps=false would
    have produced.

    `docker logs` replays a container's stderr on its own stderr, so both are
    read, through one pipe to keep them in order.

    resume_after: pick up from this moment (inclusive) instead of applying
    since/tail — see logorder.ResumePoint.

    Raises LogStreamError if docker reports a failure.
    """
    args = ["docker", "logs", "-f", "--timestamps"]
    if resume_after is not None:
        args += ["--since", resume_after.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")]
    else:
        args += ["--since", _normalize_since(since)]
        if tail is not None:
            args += ["--tail", str(tail)]
    args.append(container_name)

    proc = await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )

    assert proc.stdout is not None
    # Every line of container output carries a timestamp, so one without is
    # almost certainly docker's own error text. Hold it until we know: it's
    # the reason if docker then fails, and an ordinary line otherwise.
    untimed: list[LogLine] = []
    try:
        async for raw_bytes in _iter_lines(proc.stdout):
            log_time, content = _split_timestamp(
                _drop_chunk_timestamps(raw_bytes).decode(errors="replace"))
            line = LogLine(
                container_name=container_name,
                content=content,
                log_timestamp=log_time,
            )
            if log_time is None:
                untimed.append(line)
                continue
            for held in untimed:
                yield held
            untimed.clear()
            yield line
        returncode = await proc.wait()
        if returncode:
            raise LogStreamError(_failure_reason(untimed, returncode))
        for held in untimed:
            yield held
    finally:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        await proc.wait()


async def dump_logs(
    container_name: str,
    project: str,
    since: str | None = None,
    tail: int | None = None,
) -> list[LogLine]:
    """
    Fetch a bounded set of log lines from a container (no follow), stdout and
    stderr together. Used in dump mode.

    Raises LogStreamError if docker reports a failure; its `lines` holds
    whatever was read first.
    """
    args = ["docker", "logs", "--timestamps"]
    if since:
        args += ["--since", since]
    if tail is not None:
        args += ["--tail", str(tail)]
    args.append(container_name)

    proc = await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    stdout, _ = await proc.communicate()
    lines = []
    for raw in stdout.split(b"\n"):
        log_time, text = _split_timestamp(_drop_chunk_timestamps(raw).decode(errors="replace"))
        for content in text.splitlines():
            if content:
                lines.append(LogLine(
                    container_name=container_name, content=content, log_timestamp=log_time))
    returncode = await proc.wait()
    if returncode:
        raise LogStreamError(
            _failure_reason([l for l in lines if l.log_timestamp is None], returncode),
            [l for l in lines if l.log_timestamp is not None],
        )
    return lines


# ─── Container restart actions ─────────────────────────────────────────────────

def restart_container(container_name: str, project: str) -> bool:
    """
    Restart a single container in place (same container, same image —
    Compose will not recreate it). Returns True on success.
    """
    try:
        _run(["restart", container_name])
        return True
    except subprocess.CalledProcessError:
        return False


def restart_service(service_name: str, project: str) -> bool:
    """
    Recreate every container backing a service (picks up a new image/env if
    one is available, unlike restart_container). Returns True on success.
    """
    try:
        _run(["compose", "-p", project, "up", "-d", "--force-recreate", "--no-deps", service_name])
        return True
    except subprocess.CalledProcessError:
        return False
