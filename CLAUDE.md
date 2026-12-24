# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

```bash
# Install in editable mode (sets up both entry points)
# NOTE: dev deps are a PEP 735 dependency group, not an extra — `.[dev]`
# silently installs nothing (pip just warns "does not provide the extra").
pip install -e . --group dev
# or with uv:
uv pip install -e . --group dev

# Run the TUI app (dev mode with live reload via textual-dev)
hatch run dev
# or directly:
textual run --dev src/docker_orb/__main__.py

# Run the app normally
docker-orb

# Run all tests
pytest
# or via hatch:
hatch run test

# Run a single test file
pytest tests/test_config.py

# Run a single test class or method
pytest tests/test_config.py::TestParseStringInput::test_comma_separated
```

### Test infrastructure (local Compose stack)

```bash
cd infra
make up                 # one-shot: build + start 8 fake log-generating services
make status              # docker compose ps
make logs                 # tail all services
make logs SERVICE=worker  # tail one service
make restart              # recreate all services (picks up code changes)
make teardown             # stop and remove everything
```

The stack runs under the fixed Compose project name `logviewer-demo` (8
services: `api-gateway`, `auth-service`, `user-service`,
`notification-service`, `worker`, `database`, `cache`, `scheduler` — the
busier five run 2 containers each). It's deliberately not named
`docker-orb-*` — docker-orb doesn't prepend its own name to anything, and
container names here (`logviewer-demo-api-gateway-1`, etc.) are just this
demo's own Compose project name, same as any other stack. It also stops
itself automatically after 4 hours by default (a `reaper` service in
`docker-compose.yml`, socket-mounted, `docker stop`s the project's
containers on a timer — see `infra/README.md#auto-shutdown-after-4-hours`
for overriding/disabling it) so it's never left running unattended
indefinitely. Point docker-orb at it with:

```bash
docker-orb -n logviewer-demo --all-containers --health
docker-orb-inject -n logviewer-demo -d worker -m "ERROR: test error"
```

`docker-orb-inject` writes directly to a container's PID 1 stdout via
`docker exec ... sh -c "echo ... > /proc/1/fd/1"`, so injected messages show
up in the live stream exactly like real application logs — handy for
exercising filters/highlights/monitors without waiting for a real error.

This is a straight Compose port of kube-orb's k3d test cluster: same
Python log-generator scripts under `infra/services/`, unchanged (none of
them depended on anything Kubernetes-specific), just wired up with
`infra/docker-compose.yml` instead of k3d + k8s manifests. It also still
works fine, of course, to point docker-orb at any other real
`docker-compose.yml` project you have running.

## Release process

`.github/workflows/publish.yml` tests on 3.10/3.11/3.12 on every push/PR to
`main`, and builds + publishes to PyPI whenever a GitHub Release is
published, via PyPI Trusted Publishing (OIDC) — no stored token.

**⚠ TODO, still pending:** register this workflow as a trusted publisher on
PyPI before the first automated publish will work — pypi.org → docker-orb
project → Manage → Publishing → "Add a new publisher":
- Owner: `adlidev`
- Repository name: `docker-orb`
- Workflow filename: `publish.yml`
- Environment name: leave **blank** (no GitHub environment gate is
  configured in the workflow — that step was intentionally skipped for
  now; add `environment: pypi` back in publish.yml plus a matching
  environment under repo Settings → Environments if a manual-approval gate
  is wanted later).

Until that's done, a release will run the build/check steps fine but fail
on the actual `pypi-publish` upload step with an auth error.

Going forward, a release is: bump `version` in `pyproject.toml` → commit →
tag and publish a GitHub Release → the workflow does the rest.

## Architecture

docker-orb is a **Textual TUI** app with two entry points:

- `docker-orb` (`src/docker_orb/cli.py`) — main CLI. If enough args are provided, launches the viewer directly; otherwise falls through to the wizard.
- `docker-orb-inject` (`src/docker_orb/inject.py`) — test utility that writes messages to a container's stdout via `docker exec`, causing them to appear in the live log stream.

### Data flow

```
CLI args / Wizard
       ↓
  SessionConfig          (models.py)
       ↓
  ViewerApp              (viewer/app.py)
       ↓ asyncio workers (one per container)
  compose.stream_logs()  (compose.py)  — async subprocess, `docker logs -f`
       ↓ LogLine objects
  _ingest() → filter → _deliver_to_panels()
       ↓
  MainStreamPanel / MonitorPanel / HealthPanel / SearchPanel
```

### Key modules

| Module | Purpose |
|---|---|
| `models.py` | All shared dataclasses: `SessionConfig`, `LogLine`, `Service`, `Container`, `ContainerStatus`, `HealthConfig` |
| `compose.py` | All Docker/Compose interaction via subprocess (`docker`, `docker compose`). No Python Docker SDK. `stream_logs()` runs `docker logs -f --timestamps <container>` per container (one coroutine per container, same fan-out pattern as kube-orb's per-pod streaming) rather than a single multiplexed `docker compose logs -f`; `dump_logs()` is one-shot. `stream_logs()` normalizes `since` to `"1s"` when unset/zero (`_normalize_since()`) so a live session only collects new lines instead of replaying history. Both read the container's stderr as well as its stdout, and raise `LogStreamError` when docker fails. Log reading, reconnecting and `--since` have been checked against a live Docker daemon; **service/container discovery (`docker compose ps --format json` shape) has not** — verify it against a real Compose project before relying on it. |
| `logorder.py` | `merge_by_time()` interleaves dumped sources; `ResumePoint` lets a reconnecting stream skip lines already shown. |
| `config.py` | Persists session configs to `~/.config/docker-orb/projects/<project>/<name>.yaml` and global saved strings to `~/.config/docker-orb/strings.yaml`. Also owns pattern compilation: plain strings are `re.escape`d; `/regex/`-wrapped strings compile as real regex. |
| `colors.py` | Assigns a distinct ANSI/CSS color to each container name. |
| `jsonlog.py` | Detects single-JSON-object log lines and extracts level/message/timestamp (checking a few conventional key names) for the optional readable-formatting toggle. Detection runs regardless of the toggle, since the Enter-for-detail view needs it too. |
| `viewer/app.py` | `ViewerApp` — the main Textual `App`. Owns the log buffer, pause state, pattern state, and container/service lifecycle. |
| `viewer/panels/` | Four panels: `MainStreamPanel` (primary log display), `SearchPanel` (live search), `MonitorPanel` (passive pattern accumulation), `HealthPanel` (restart/health alerts). |
| `viewer/widgets.py` | Shared widgets: `StringEditModal` (F/H/M editing), `SaveDialog`, `ContainerSelectorModal`, `PaneSizeModal`, `JsonDetailModal`, `MonitorContextModal`. |
| `wizard/` | Three-tab Textual wizard (`SinglePageWizard` screen) — Targets → Strings → Options — produces a `SessionConfig`. |

### Pattern matching

Filters, highlights, and monitors all share the same matching syntax (in `config.py`):
- Plain strings are matched as literals (dots and special chars are escaped).
- `/pattern/` strings are compiled as regex.
- Comma-separated input is parsed by `parse_string_input()`.

### Package layout

`src/docker_orb/` is the canonical source package.

### Provenance

docker-orb started as a sibling port of [kube-orb](https://github.com/adlidev/kube-orb):
the Textual viewer/wizard/panel layer (~3900 lines) was carried over largely
unchanged since it only ever depended on generic `LogLine`/container-name
concepts, not Kubernetes specifics. The Kubernetes-coupled layer — `kubectl.py`, the `Deployment`/`Pod` models, and
the k3d test infra — was replaced with `compose.py`, `Service`/`Container`
models, and an `infra/docker-compose.yml` port of the same test-log
services. The two projects are maintained independently going forward;
changes to one don't automatically apply to the other.
