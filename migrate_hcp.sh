#!/bin/sh
# One-time HCP → GitHub Releases migration wrapper.
# See scripts/migrate_hcp_to_github.py --help
set -eu
cd "$(dirname "$0")"
exec python3 ./scripts/migrate_hcp_to_github.py "$@"
