#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

case "${1:-test}" in
  test)
    ./.venv/bin/python -m pytest -q
    ;;
  dev)
    ./.venv/bin/python -m docker_orb
    ;;
  install)
    ./.venv/bin/pip install -e . --group dev
    ;;
  *)
    echo "Usage: $0 {test|dev|install}" >&2
    exit 1
    ;;
esac
