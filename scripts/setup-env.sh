#!/usr/bin/env bash
# Create the project virtualenv and install dependencies.
#
# This is an explicit, user-visible step (not something the tooling does
# silently on first run) because it reaches the network and mutates the
# machine. Run it once per clone:
#
#   scripts/setup-env.sh
#
# Idempotent: re-running upgrades the venv in place and is safe.
#
# It also enables the versioned pre-commit hook (see .githooks/) that refuses
# commits leaking personal data into this public repository. That part touches
# `git config core.hooksPath`, which is reported below when it changes.

set -euo pipefail

# Resolve the repository root from this script's own location, never from the
# caller's working directory (AGENTS.md Rule 6).
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd)"
VENV="$REPO_ROOT/.venv"

PYTHON="${PYTHON:-python3}"

if ! command -v "$PYTHON" >/dev/null 2>&1; then
  echo "ERROR: '$PYTHON' not found. Set PYTHON to a Python 3.10+ interpreter." >&2
  exit 1
fi

if ! PYVER="$("$PYTHON" -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")' 2>/dev/null)"; then
  echo "ERROR: could not determine the version of '$PYTHON'." >&2
  exit 1
fi
if [ "${PYVER%%.*}" -lt 3 ] || { [ "${PYVER%%.*}" -eq 3 ] && [ "${PYVER##*.}" -lt 10 ]; }; then
  echo "ERROR: Python 3.10 or newer is required (found $PYVER at $PYTHON)." >&2
  exit 1
fi
echo "using python $PYVER ($PYTHON)"

if [ ! -d "$VENV" ]; then
  echo "creating venv at $VENV"
  "$PYTHON" -m venv "$VENV"
else
  echo "venv already present at $VENV"
fi

echo "installing dependencies"
"$VENV/bin/pip" install --quiet --upgrade pip
"$VENV/bin/pip" install --quiet -r "$REPO_ROOT/requirements-dev.txt"

# Enable the versioned git hooks so the leak check runs on every commit here.
if command -v git >/dev/null 2>&1 && git -C "$REPO_ROOT" rev-parse --git-dir >/dev/null 2>&1; then
  current="$(git -C "$REPO_ROOT" config --get core.hooksPath || true)"
  if [ "$current" != ".githooks" ]; then
    git -C "$REPO_ROOT" config core.hooksPath .githooks
    echo "set core.hooksPath = .githooks (was: ${current:-<unset>})"
  else
    echo "core.hooksPath already .githooks"
  fi
  chmod +x "$REPO_ROOT/.githooks/pre-commit" 2>/dev/null || true
fi

echo
echo "done. Run the tooling with:"
echo "  scripts/pf --help"
echo
echo "Ledger validation uses $("$VENV/bin/python" -c 'import beancount; print(beancount.__version__)' 2>/dev/null || echo 'beancount not importable')."
