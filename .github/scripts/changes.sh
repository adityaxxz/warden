#!/usr/bin/env bash
# Which parts of the repo changed since a base commit (D-61)? Prints `api=`, `dashboard=` and
# `deploy=` lines for $GITHUB_OUTPUT.
# Usage: changes.sh <base sha> [head]
#
# The base must be a commit whose code is known good (the last green CI run, or the live version),
# not just the previous push: otherwise a dashboard push after a red API push would go green.
# No base, or one that is not in this clone: everything counts as changed.
set -euo pipefail

base="${1:-}"
head="${2:-HEAD}"

if [ -z "$base" ] || ! git cat-file -e "${base}^{commit}" 2>/dev/null; then
  echo "no usable base commit ('${base}'): everything counts as changed" >&2
  printf 'api=true\ndashboard=true\ndeploy=true\n'
  exit 0
fi

# --no-renames: a file moved out of a folder must still count as a change to that folder.
files="$(git diff --name-only --no-renames "$base" "$head")"
printf 'changed since %s:\n%s\n' "$base" "$files" >&2

changed() { # <output name> <path pattern>
  if grep -qE "$2" <<< "$files"; then echo "$1=true"; else echo "$1=false"; fi
}

ci='\.github/workflows/ci\.yml$|\.github/scripts/'
changed api "^(api/|evals/|demo-repos/|${ci})" # the API tests read evals/ and a demo repo's policy
changed dashboard "^(dashboard/|${ci})"
changed deploy '^(api/|deploy/)'
