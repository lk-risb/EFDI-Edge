#!/usr/bin/env bash
# Regenerate compose/requirements.lock (exact versions + sha256 of every file) from compose/requirements.txt. Needs uv and network.
set -euo pipefail
cd "$(dirname "$0")/.."
uv pip compile --universal --python-version 3.11 --generate-hashes --quiet compose/requirements.txt -o compose/requirements.lock
echo "wrote compose/requirements.lock ($(grep -c 'sha256:' compose/requirements.lock) hashes)"
