#!/bin/sh
# Usage: ./install.sh /path/to/repo
set -eu
REPO="${1:?repo path required}"
python3 "$(dirname "$0")/te.py" --repo "$REPO" install
python3 "$(dirname "$0")/te.py" --repo "$REPO" smoke
