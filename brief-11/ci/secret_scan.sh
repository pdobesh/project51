#!/usr/bin/env bash
# Look for keys, account IDs and personal e-mail addresses in the tracked files and in the history, with the rules in
# .gitleaks.toml. Needs the whole history (fetch-depth: 0). Findings are redacted: the log is public.
#
#   bash ci/secret_scan.sh              download the pinned gitleaks, compare its SHA-256, scan
#   GITLEAKS=<path> bash ci/secret_scan.sh    scan with a gitleaks that is already there
#
# Version and hash as in Brief 5b (project45b/tools/gitleaks.sha256); .pre-commit-config.yaml pins the same version.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

readonly VERSION=8.30.1
readonly SHA256=551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
if [ -z "${GITLEAKS:-}" ]; then
  archive="gitleaks_${VERSION}_linux_x64.tar.gz"
  curl -fsSL --proto '=https' --tlsv1.2 --retry 3 -o "$work/$archive" \
    "https://github.com/gitleaks/gitleaks/releases/download/v$VERSION/$archive"
  echo "$SHA256  $work/$archive" | sha256sum --check --quiet
  mkdir "$work/bin"
  tar -xzf "$work/$archive" -C "$work/bin" gitleaks
  GITLEAKS="$work/bin/gitleaks"
fi

if [ "$(git rev-parse --is-shallow-repository)" != false ]; then
  echo "secret_scan.sh: this clone has no full history" >&2
  exit 1
fi

# The tracked files only: a local checkout also holds virtual environments and build folders.
mkdir "$work/tree"
git archive HEAD | tar -x -C "$work/tree"
options=(--config "$PWD/.gitleaks.toml" --redact --no-banner --verbose)
status=0
echo "== tracked files"
"$GITLEAKS" dir "$work/tree" "${options[@]}" || status=1
echo "== history"
"$GITLEAKS" git . "${options[@]}" || status=1
exit "$status"
