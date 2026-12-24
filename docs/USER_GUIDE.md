# docker-orb User Guide

docker-orb is a terminal UI for tailing and searching Docker Compose
container logs. It shells out to your existing `docker`/`docker compose`
CLI for everything — there's no separate auth/config to set up, and no
Python Docker SDK involved. If `docker compose ps` works in your project
directory, docker-orb works.

- [Getting started](#getting-started)
- [The setup wizard](#the-setup-wizard)
- [CLI flags](#cli-flags)
- [The viewer](#the-viewer)
  - [Keybindings](#keybindings)
  - [Panels](#panels)
  - [Pausing and resuming](#pausing-and-resuming)
  - [Resizing panes](#resizing-panes)
  - [JSON log formatting](#json-log-formatting)
  - [Collapsing repeated lines](#collapsing-repeated-lines)
- [Pattern syntax (filters / highlights / monitors)](#pattern-syntax-filters--highlights--monitors)
- [Saved patterns vs. saved configs](#saved-patterns-vs-saved-configs)
- [Container health monitoring](#container-health-monitoring)
- [Stream mode vs. dump mode](#stream-mode-vs-dump-mode)
- [docker-orb-inject](#docker-orb-inject)
- [Config file locations](#config-file-locations)

## Getting started

```bash
docker-orb
```

Run with no arguments and you get the interactive setup wizard. Once you know
what you want, you can skip straight to the viewer:

```bash
docker-orb -n production -p api-gateway -p worker
```

## The setup wizard

The wizard is a three-tab form:

1. **Targets** — pick a project (or type one manually), select which
   services to watch, and choose Stream or Dump mode.
   - **Services to watch** shows a checkbox per service in the project.
     "Select all" / "Clear all" are shortcuts.
   - You can also load a previously **saved config** from the dropdown at
     the top of this tab, which pre-fills everything below (project,
     services, patterns, options) — see
     [Saved patterns vs. saved configs](#saved-patterns-vs-saved-configs).
2. **Patterns** — configure filters, highlights, and monitors. Each section
   shows your globally saved patterns as checkboxes (check to activate for
   this session) plus a text box to add new ones. A "Save new to list"
   checkbox controls whether anything you type here also gets added to your
   global saved patterns for next time.
3. **Options** — container health monitoring, display options (full-line coloring,
   line wrap, JSON log formatting), and a name field if you want to save
   this configuration.

Press **Ctrl+Q** at any point to cancel out of the wizard without launching.

## CLI flags

Skip the wizard entirely by passing enough on the command line:

| Flag | Description |
|---|---|
| `-n, --project NAME` | Docker Compose project name. Defaults to the current directory's compose project. |
| `-p, --container NAME` | Service name to watch. Repeatable (`-p a -p b`). |
| `--all-containers` | Watch every service in the project. |
| `--stream` | Live tail mode (default). |
| `--dump` | Fetch existing logs once and exit — see [Stream mode vs. dump mode](#stream-mode-vs-dump-mode). |
| `--tail N` | (Dump mode) Fetch only the last N lines. |
| `--since DURATION` | How far back to fetch, e.g. `1h`, `30m`. In stream mode this also sets the initial look-back window (default: none — new lines only). |
| `-c, --config NAME` | Load a saved config by name (scoped to the project). |
| `--save-config NAME` | Save this session's config under `NAME` before launching. |
| `-f, --filter PATTERN` | Hide matching lines. Repeatable. Use `/regex/` for a regex pattern. |
| `-H, --highlight PATTERN` | Highlight matching lines. Repeatable. |
| `-m, --monitor PATTERN` | (Stream mode) Collect matching lines in the monitor panel. Repeatable. |
| `--health` | Enable the container health panel. |
| `--health-interval MINUTES` | Health check poll interval (default: 5, minimum: 1). |
| `--wizard` | Force the wizard even if enough flags were given to skip it. |

Providing neither `-p`/`--all-containers` nor `-c` launches the wizard automatically.

## The viewer

### Keybindings

| Key | Action |
|---|---|
| `F` | Edit **filters** live |
| `H` | Edit **highlights** live |
| `M` | Edit **monitors** live (stream mode only) |
| `Space` | Pause / resume the live stream |
| `/` | Open search |
| `Esc` | Close search |
| `T` | Toggle color mode (container-name-only vs. full-line coloring) |
| `W` | Toggle line wrap |
| `P` | Add/remove services from the live stream |
| `L` | Set pane sizes by percentage |
| `J` | Toggle JSON log formatting (readable vs. raw) |
| `C` | Toggle collapsing consecutive identical lines |
| `Enter` | (After clicking a detected JSON line) show its full pretty-printed JSON |
| `Ctrl+S` | Save the buffered log to a file |
| `Ctrl+Q` | Quit |

Additionally, in the **health panel** (when focused): `R` restarts the
selected container, `Shift+R` does a rollout restart of its service, `D`
dismisses the selected row.

### Panels

- **Main stream** — the primary merged, colorized log view. Click a panel's
  header to collapse/expand it. Drag across text to select it and press
  `Ctrl+C` to copy; the view pauses while you do.
- **Search** (`/`) — searches everything currently buffered. Double-click a
  result to pause and jump to that point in the main stream.
- **Monitor** (stream mode) — lines matching your monitor patterns are copied
  here as they arrive, without disturbing your position in the main stream.
  Double-click a hit to pause and jump to it, same as search. Click once to
  select it, then press `Enter` to see it with a few lines of that same
  container's surrounding log output (like `grep -C`) in a modal — the monitor
  list itself only ever shows the matching line, which is often not enough
  on its own to tell what happened. Inside the modal, `+`/`-` grow or shrink
  how many lines of context are shown.
- **Container health** (`--health`) — hidden until a watched container becomes unhealthy
  (not `Running`, or its restart count crosses the threshold). See
  [Container health monitoring](#container-health-monitoring).

### Pausing and resuming

The stream auto-pauses whenever you'd otherwise lose your place: scrolling
up, clicking a line, or dragging the scrollbar thumb. A paused stream flashes
a bright `⏸ PAUSED` bar so it's hard to miss, and shows how many lines have
buffered up behind it. Press `Space`, or scroll back to the bottom, to resume
— buffered lines get delivered in order, nothing is dropped (up to a 500-line
cap on the resume flush; the full session buffer itself holds up to 20,000
lines regardless; a dump keeps everything it fetched).

Opening the filter/highlight/monitor editor (`F`/`H`/`M`) also pauses the
main view while it's open, and automatically resumes when you close it
(whether you apply changes or cancel).

Note: dragging the scrollbar thumb depends on your terminal sending mouse
motion events while the button is held — this works in most standalone
terminal apps, but VSCode's integrated terminal has been observed not to
send them, making the thumb undraggable there. Scrolling with the wheel or
keyboard still works normally either way.

### Resizing panes

Press `L` to open a modal where you can set an exact percentage for each
currently-visible, expanded pane. The main stream always keeps a 20-row
minimum regardless of what you enter.

### JSON log formatting

Most structured loggers emit one JSON object per line, which is hard to
scan as raw text. docker-orb detects lines that are a single JSON object and
can reformat them as:

```
12:34:56  ERROR  request failed  status=500 method=GET path=/api/v1/users
```

pulling out a timestamp, level, and message from a few conventional key
names (`level`/`lvl`/`severity`; `message`/`msg`/`text`;
`timestamp`/`time`/`ts`/`@timestamp`), coloring the level by severity, and
appending every other field as trailing `key=value` context. Lines that
aren't JSON are left untouched either way.

- Turn it on by default from the wizard's Options tab ("Format JSON logs"),
  or toggle it live with `J`.
- Detection runs regardless of whether formatting is on — click a detected
  JSON line (formatted or still raw) and press `Enter` to open a modal with
  the full pretty-printed object, including any fields not shown inline.
- Because filters/highlights match against the *raw* line, not the
  reformatted display, they keep working normally either way. A highlight
  match on a formatted JSON line emphasizes the whole message instead of a
  precise span, since character offsets from the raw text don't carry over
  to the reformatted one.

### Collapsing repeated lines

journalctl-style collapsing for a container stuck crash-looping or spamming the
same error: when a line from a container repeats identically right after itself,
docker-orb shows it once and folds every immediate repeat into a single
`↻ last line repeated N times` marker instead of flooding the stream with
copies of the same line.

- Turn it on by default from the wizard's Options tab ("Collapse repeated
  lines"), or toggle it live with `C`.
- Only *consecutive* lines from the *same container* collapse — a repeat that's
  interrupted by any other line (even the exact same message from a
  different container) starts a new run instead of extending the old one.
- If a run never breaks (the container repeats the same line forever), a
  "still repeating…" checkpoint marker is flushed periodically so the
  stream doesn't look frozen while it's actually still collapsing lines.
- The underlying buffer still holds every individual line — collapsing is
  purely a main-stream display simplification. Search, save-to-file, and
  monitor hits are unaffected and still see every occurrence.

## Pattern syntax (filters / highlights / monitors)

A pattern is either:

- **A plain string** — matched literally (matched as a substring; special
  regex characters are escaped, so `5[0-9]{2}` matches those literal
  characters, not a character class).
- **A `/regex/`-wrapped string** — compiled as a real Python regular
  expression. `/5[0-9]{2}/` matches any 3-digit HTTP status code starting
  with 5.

When entering multiple patterns in one input, separate them with commas:
`ERROR, timeout, /5[0-9]{2}/`. Wrap a pattern in quotes if it needs to
contain a literal comma: `"GET /api, POST /api"`.

Each category (filters/highlights/monitors) has its own case-sensitivity
toggle ("Ignore case" in the wizard).

Filters set before launch discard matching lines as they arrive. Filters you
add while running (`F`) only hide lines, from every panel, search and saved
files, so removing one brings its lines back.

## Saved patterns vs. saved configs

These are two different, complementary things:

- **Saved patterns** (`~/.config/docker-orb/strings.yaml`) are a global,
  project-independent library of filter/highlight/monitor strings you've
  used before. In the wizard's Patterns tab, or the viewer's live F/H/M
  editor, they show up as checkboxes — check to activate for this session,
  and anything new you type can optionally be added back to this list via
  the "Save new" checkbox.
- **Saved configs** (`~/.config/docker-orb/projects/<ns>/<name>.yaml`) are a
  complete session snapshot — project, services, active patterns, mode,
  health settings, display options — saved under a name and reloaded with
  `-c NAME` or from the wizard's dropdown.

## Container health monitoring

Enable with `--health` or the wizard's Options tab. On an interval (default
5 minutes, `--health-interval` to change it — minimum 1), docker-orb polls the
watched containers' status and flags any container that is:

- not in the `Running` phase, or
- has restarted `restart_threshold` or more times since the session started
  (default threshold: 1 — i.e. any restart at all).

Flagged containers appear in the health panel with their status, restart delta,
and age, and stay there until you dismiss them (`D`) or double-click to add
that container's service to the live stream. `R` restarts the container in
place (`docker restart`); `Shift+R` recreates every container backing its
service (`docker compose up -d --force-recreate`), picking up a new
image/env if one is available. Both ask for confirmation first.

Note: the health poller tracks a fixed list of container names captured when the
session starts. If a container is deleted and replaced (new container name), the
replacement isn't automatically picked up until you restart the session.

## Stream mode vs. dump mode

- **Stream** (default) — `docker logs -f --timestamps` per container, live and
  ongoing. By default (or if you enter `0`) only *new* lines are collected
  from the moment the session starts — pass `--since` explicitly if you also
  want some history when it starts. (Under the hood docker-orb asks for
  `--since 1s` rather than an empty value, since `docker logs -f` without a
  `--since` bound dumps a container's entire buffered history before it
  starts following.)

  With `--since` set, each container's history streams in concurrently and isn't
  guaranteed to arrive in chronological order across containers, so docker-orb holds
  that initial backlog and sorts it by each line's real timestamp before
  displaying anything — otherwise you'd see one container's whole backlog, then
  the next container's, instead of properly interleaved history. This means
  **nothing appears until every container's backlog has been fetched**, which can
  take several seconds for a long duration or high-volume containers (capped at 5
  seconds, or at 3000 buffered lines — after either limit it displays what
  it has rather than waiting indefinitely). Ongoing live lines after that
  catch-up aren't affected.
- **Dump** (`--dump`) — fetches existing logs once per container (bounded by
  `--tail` and/or `--since`) and exits. No live follow, no monitor panel, no
  health polling. Useful for scripting or a quick one-off look.

## docker-orb-inject

A small companion CLI for testing docker-orb itself (or just generating test
traffic): writes a message directly to a container's stdout via `docker exec`, so
it shows up in the live log stream exactly like a real log line.

```bash
docker-orb-inject                                    # interactive: pick a container, then type messages
docker-orb-inject -n myapp -d api -m "ERROR: test error"
docker-orb-inject -n myapp -c myapp-api-1 --no-prefix -m "raw message"
```

Flags: `-n/--project`, `-d/--service` (picks a container from it),
`-c/--container` (exact container name), `-m/--message` (repeatable; omit for
interactive mode), `--prefix`/`--no-prefix` (default prefix is `[TEST] `).

## Config file locations

| Path | Contents |
|---|---|
| `~/.config/docker-orb/strings.yaml` | Global saved filters/highlights/monitors |
| `~/.config/docker-orb/projects/<ns>/<name>.yaml` | Saved session configs, one file per name, per project |

Both are plain YAML and safe to hand-edit — the wizard's "Edit in text
editor" button opens `strings.yaml` directly in `$EDITOR` (or your OS's
default text editor if `$EDITOR` isn't set). A pattern that happens to look
like a bracketed list in YAML (e.g. `[debug]`) is fine either quoted
(`'[debug]'`) or bare — docker-orb recognizes YAML's unquoted-flow-sequence
parsing of it and recovers the literal string either way.
