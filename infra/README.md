# docker-orb — Test Infrastructure

A local Docker Compose stack with eight dummy microservices that generate
realistic, interacting log output — the test harness for `docker-orb`.
Ported from kube-orb's `infra/` (same Python log-generator scripts,
unchanged); this version runs on plain `docker compose` instead of a k3d
Kubernetes cluster, so there's no separate cluster tool to install — just
Docker Desktop (or another Compose v2-compatible Docker engine).

The stack's project name is `logviewer-demo`, not `docker-orb` — docker-orb
doesn't prepend its own name to anything; container names here are just
whatever this demo's `docker-compose.yml` happens to be named, same as any
other Compose project.

## Prerequisites

**Docker Desktop** (or Docker Engine + the Compose v2 plugin) must be
installed and running. Verify with:

```bash
docker compose version
```

## Quick start

```bash
cd infra
make up
```

Or without `make`:

```bash
cd infra
docker compose -p logviewer-demo up -d --build \
  --scale api-gateway=2 --scale auth-service=2 --scale notification-service=2 \
  --scale user-service=2 --scale worker=2
```

Then, from anywhere:

```bash
docker-orb -n logviewer-demo --all-containers --health
```

(`-n logviewer-demo` matches the `name:` pinned at the top of
`docker-compose.yml`, so it works regardless of which directory you run
`docker-orb` from.)

## Services

| Service | Log format | Pace | Highlights |
|---|---|---|---|
| `api-gateway` | JSON | Fast (0.3–3 s) | HTTP method/path/status/latency, rate limit warnings, upstream errors |
| `auth-service` | logfmt | Medium (0.8–2.5 s) | Login events, JWT validation, brute-force detection |
| `user-service` | Timestamped text | Medium (0.7–2 s) | DB queries, cache hit/miss, slow query warnings, CRUD |
| `notification-service` | Nested JSON | Slow (1.5–4 s) | Email bounces/retries, webhook delivery, queue depth |
| `worker` | Bracketed text | Slow+bursty (2–8 s) | Multi-step jobs with progress, failures, scheduled triggers |
| `database` | — | — | Backing service, 1 replica |
| `cache` | — | — | Backing service, 1 replica |
| `scheduler` | — | — | Backing service, 1 replica |

`api-gateway`, `auth-service`, `user-service`, `notification-service`, and
`worker` run with **2 containers each** to simulate real multi-container
scenarios (important for testing docker-orb's interleaving and
container-selection features). `database`, `cache`, and `scheduler` run
with 1.

### Log levels in use

`DEBUG`, `INFO`, `WARN`, `ERROR` — all services emit all levels to give you
something to filter and highlight.

### Good filter/monitor test cases

| Pattern | What it hits |
|---|---|
| `ERROR` | Cross-service errors (DB failures, provider errors, job failures) |
| `WARN` | Rate limits, slow queries, bounces, brute force |
| `brute force` | Auth-service attack detection |
| `slow query` | User-service DB performance warnings |
| `job failed` | Worker job failures |
| `req-` | Any request ID (for tracing a request across services) |
| `usr-10042` | A specific user across all services |

## Make targets

```bash
make up          # build + start everything (with the replica counts above)
make build        # build images only, no start
make status       # docker compose ps
make logs         # tail all services (Ctrl-C to stop)
make logs SERVICE=auth-service  # tail one service
make restart      # recreate every service (picks up code/image changes)
make teardown     # stop and remove everything
```

## Rebuilding after code changes

```bash
make restart
```

## Injecting test log lines

```bash
docker-orb-inject -n logviewer-demo -d worker -m "job failed: OOM killed"
```

## Auto-shutdown after 4 hours

A `reaper` service in `docker-compose.yml` sleeps for `TIMEOUT_SECONDS`
(default `14400` = 4 hours) then stops every container in this project via
the Docker socket, so a forgotten demo stack doesn't run indefinitely in the
background. It only **stops** containers — they aren't removed, so
`make up` starts the same containers right back up, and `make teardown`
removes everything for good.

```bash
make logs SERVICE=reaper           # see the countdown, or confirm it fired
TIMEOUT_SECONDS=7200 make up       # override the duration (here: 2 hours)
```

`make restart` recreates the reaper along with everything else, which
re-arms the timeout from zero. To disable auto-shutdown entirely, delete
(or comment out) the `reaper` service in `docker-compose.yml`.
