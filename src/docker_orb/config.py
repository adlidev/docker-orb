"""
Config management for docker-orb.

Storage layout under ~/.config/docker-orb/:
  strings.yaml               — global saved string lists (filters/highlights/monitors)
  projects/<proj>.yaml       — per-project saved session configs
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

from .models import HealthConfig, LogMode, SavedStrings, SessionConfig

CONFIG_DIR = Path.home() / ".config" / "docker-orb"
STRINGS_FILE = CONFIG_DIR / "strings.yaml"
PROJECTS_DIR = CONFIG_DIR / "projects"


# ─── Helpers ─────────────────────────────────────────────────────────────────

def _ensure_dirs() -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    PROJECTS_DIR.mkdir(parents=True, exist_ok=True)


class ConfigFileError(Exception):
    """A config file exists but can't be used, e.g. a typo from hand-editing."""

    def __init__(self, path: Path, reason: str) -> None:
        super().__init__(f"Can't read {path}: {reason}")
        self.path = path


class PatternError(ValueError):
    """A /regex/ pattern that doesn't compile."""


def _load_yaml(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        with path.open() as f:
            data = yaml.safe_load(f)
    except yaml.MarkedYAMLError as exc:
        mark = exc.problem_mark
        where = f" on line {mark.line + 1}" if mark else ""
        raise ConfigFileError(path, f"{exc.problem or 'invalid YAML'}{where}") from exc
    except (yaml.YAMLError, UnicodeDecodeError) as exc:
        raise ConfigFileError(path, "invalid YAML") from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigFileError(path, "expected a list of settings (name: value)")
    return data


def _normalize_string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    normalized: list[str] = []
    for item in value:
        if isinstance(item, str):
            normalized.append(item)
        elif isinstance(item, list):
            # A hand-edited strings.yaml with an unquoted bracketed literal
            # like "[debug]" parses as YAML flow-sequence syntax (a nested
            # list) instead of the string the user meant. Reconstruct the
            # original bracketed text rather than losing the pattern or
            # emitting Python's list repr (e.g. "['debug']").
            normalized.append(f"[{', '.join(str(x) for x in item)}]")
        elif item is not None:
            normalized.append(str(item))
    return normalized


def _save_yaml(path: Path, data: dict) -> None:
    _ensure_dirs()
    with path.open("w") as f:
        yaml.dump(data, f, default_flow_style=False, sort_keys=False, allow_unicode=True)


# ─── String parsing ───────────────────────────────────────────────────────────

def parse_string_input(raw: str) -> list[str]:
    """
    Parse a comma-separated input string into individual match patterns.
    Quoted tokens (for strings containing commas) are handled.
    Each token is stripped of whitespace.

    Examples:
        'ERROR, timeout'         → ['ERROR', 'timeout']
        '/5[0-9]{2}/, WARN'     → ['/5[0-9]{2}/', 'WARN']
        '"GET /api, POST /api"'  → ['GET /api, POST /api']
    """
    tokens: list[str] = []
    current = ""
    in_quote = False

    for char in raw:
        if char == '"':
            in_quote = not in_quote
        elif char == "," and not in_quote:
            token = current.strip()
            if token:
                tokens.append(token)
            current = ""
        else:
            current += char

    token = current.strip()
    if token:
        tokens.append(token)

    return tokens


def is_regex_pattern(s: str) -> bool:
    """Return True if the string uses /pattern/ regex syntax."""
    return s.startswith("/") and s.endswith("/") and len(s) > 2


def compile_pattern(s: str, ignore_case: bool = False) -> re.Pattern:
    """
    Compile a match string into a regex Pattern.
    /pattern/ strings are compiled as regex.
    Plain strings are compiled as literal (re.escape).
    Raises PatternError if a regex is invalid.
    """
    flags = re.IGNORECASE if ignore_case else 0
    if is_regex_pattern(s):
        try:
            return re.compile(s[1:-1], flags)
        except re.error as exc:
            raise PatternError(f"Invalid regex {s}: {exc}") from exc
    return re.compile(re.escape(s), flags)


def matches(line: str, patterns: list[re.Pattern]) -> bool:
    """Return True if line matches any of the compiled patterns."""
    return any(p.search(line) for p in patterns)


def compile_patterns(strings: list[str], ignore_case: bool = False) -> list[re.Pattern]:
    return [compile_pattern(s, ignore_case) for s in strings]


# ─── Saved strings ────────────────────────────────────────────────────────────

def load_saved_strings() -> SavedStrings:
    data = _load_yaml(STRINGS_FILE)
    return SavedStrings(
        filters=_normalize_string_list(data.get("filters", [])),
        highlights=_normalize_string_list(data.get("highlights", [])),
        monitors=_normalize_string_list(data.get("monitors", [])),
    )


def save_saved_strings(strings: SavedStrings) -> None:
    _save_yaml(STRINGS_FILE, {
        "filters": strings.filters,
        "highlights": strings.highlights,
        "monitors": strings.monitors,
    })


def add_to_saved_strings(
    category: str,
    new_strings: list[str],
) -> None:
    """
    Append new_strings to the given category ('filters'|'highlights'|'monitors')
    in the global strings file, deduplicating.
    """
    saved = load_saved_strings()
    existing = getattr(saved, category)
    merged = existing + [s for s in new_strings if s not in existing]
    setattr(saved, category, merged)
    save_saved_strings(saved)


# ─── Session configs ──────────────────────────────────────────────────────────

def _ns_config_path(project: str, name: str) -> Path:
    safe_name = re.sub(r"[^\w\-]", "_", name)
    return PROJECTS_DIR / project / f"{safe_name}.yaml"


def list_saved_configs(project: str) -> list[str]:
    """Return names of saved configs for a project."""
    proj_dir = PROJECTS_DIR / project
    if not proj_dir.exists():
        return []
    return [p.stem for p in sorted(proj_dir.glob("*.yaml"))]


def list_all_saved_configs() -> list[tuple[str, str]]:
    """Return (project, name) for every saved config across all projects."""
    if not PROJECTS_DIR.exists():
        return []
    result = []
    for proj_dir in sorted(PROJECTS_DIR.iterdir()):
        if proj_dir.is_dir():
            for p in sorted(proj_dir.glob("*.yaml")):
                result.append((proj_dir.name, p.stem))
    return result


def load_session_config(project: str, name: str) -> SessionConfig | None:
    path = _ns_config_path(project, name)
    data = _load_yaml(path)
    if not data:
        return None

    try:
        mode = LogMode(data.get("mode", "stream"))
    except ValueError as exc:
        raise ConfigFileError(path, str(exc)) from exc

    health_data = data.get("health") or {}
    return SessionConfig(
        project=project,
        services=data.get("services", []),
        mode=mode,
        tail=data.get("tail"),
        since=data.get("since"),
        filters=_normalize_string_list(data.get("filters", [])),
        highlights=_normalize_string_list(data.get("highlights", [])),
        monitors=_normalize_string_list(data.get("monitors", [])),
        filters_ignore_case=data.get("filters_ignore_case", False),
        highlights_ignore_case=data.get("highlights_ignore_case", False),
        monitors_ignore_case=data.get("monitors_ignore_case", False),
        line_wrap=data.get("line_wrap", True),
        color_full_line=data.get("color_full_line", False),
        json_format=data.get("json_format", False),
        collapse_repeats=data.get("collapse_repeats", False),
        health=HealthConfig(
            enabled=health_data.get("enabled", False),
            interval_minutes=health_data.get("interval_minutes", 5),
            restart_threshold=health_data.get("restart_threshold", 1),
        ),
        name=name,
    )


def save_session_config(config: SessionConfig) -> None:
    """Save a session config under its project. config.name must be set."""
    if not config.name:
        raise ValueError("SessionConfig.name must be set before saving")

    proj_dir = PROJECTS_DIR / config.project
    proj_dir.mkdir(parents=True, exist_ok=True)

    path = _ns_config_path(config.project, config.name)
    _save_yaml(path, {
        "services": config.services,
        "mode": config.mode.value,
        "tail": config.tail,
        "since": config.since,
        "filters": config.filters,
        "highlights": config.highlights,
        "monitors": config.monitors,
        "filters_ignore_case": config.filters_ignore_case,
        "highlights_ignore_case": config.highlights_ignore_case,
        "monitors_ignore_case": config.monitors_ignore_case,
        "line_wrap": config.line_wrap,
        "color_full_line": config.color_full_line,
        "json_format": config.json_format,
        "collapse_repeats": config.collapse_repeats,
        "health": {
            "enabled": config.health.enabled,
            "interval_minutes": config.health.interval_minutes,
            "restart_threshold": config.health.restart_threshold,
        },
    })
