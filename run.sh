#!/bin/sh
set -eu
cd "$(dirname "$0")"
exec "${PROJECT_PYTHON:-python3}" -B scripts/experiment.py "$@"
