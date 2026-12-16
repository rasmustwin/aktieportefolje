#!/usr/bin/env bash
# Henter nye kurser og bygger dashboardet. Brug --aaben for at åbne det bagefter.
set -euo pipefail
cd "$(dirname "$0")/.."
exec .venv/bin/portefolje opdater "$@"
