#!/usr/bin/env bash
# Validate the data, then build the whole static site into dist/.
set -euo pipefail
cd "$(dirname "$0")/.."

python3 scripts/validate.py
rm -rf dist
python3 scripts/build_catalog.py
python3 scripts/generate_feeds.py
python3 scripts/build_site.py
echo "Built $(find dist -type f | wc -l | tr -d ' ') files in dist/"
