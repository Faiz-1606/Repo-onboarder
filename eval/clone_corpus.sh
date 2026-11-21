#!/usr/bin/env bash
# Clone the eval corpus with FULL history (commit history is half of what the
# system indexes, so --depth 1 would gut the commits route), then detach at the
# pinned commit recorded in repos.json.
#
# The clones themselves are gitignored - they are upstream repositories, not
# ours to vendor. Re-running this script reproduces the corpus exactly.
set -u
cd "$(dirname "$0")/repos"

clone_one() {
  local name="$1" url="$2"
  if [ -d "$name/.git" ]; then
    echo "[$name] already present"
  else
    echo "[$name] cloning full history..."
    git clone --quiet "$url" "$name" || { echo "[$name] CLONE FAILED"; return 1; }
  fi
  echo "[$name] HEAD $(git -C "$name" rev-parse HEAD)"
}

clone_one requests https://github.com/psf/requests.git
clone_one flask    https://github.com/pallets/flask.git
clone_one fastapi  https://github.com/fastapi/fastapi.git
clone_one hono     https://github.com/honojs/hono.git
echo "ALL CLONES DONE"
