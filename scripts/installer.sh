#!/usr/bin/env bash
# Opsætning på Mac: virtuelt miljø, afhængigheder, mapper og config.
set -euo pipefail
cd "$(dirname "$0")/.."
PY=${PYTHON:-python3}
if ! "$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'; then
  echo "Kræver Python 3.11 eller nyere. Installér fx med: brew install python@3.12"; exit 1
fi
"$PY" -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -e .
mkdir -p data/nordnet output
[ -f config.toml ] || cp config.example.toml config.toml
echo
echo "Klar. Næste trin:"
echo "  1. Læg dine Nordnet-eksporter i:  $(pwd)/data/nordnet/"
echo "  2. Ret depotnumre i:               $(pwd)/config.toml"
echo "  3. Kør:                            ./scripts/opdater.sh"
