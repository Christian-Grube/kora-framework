#!/bin/sh
# Update this KORA installation with one command (1.41.1):
#
#   ./update.sh            fetch the newest version, build it and start it
#   ./update.sh --check    only say whether a newer version exists
#
# Run it in the folder of the installation, as the user who started KORA with docker compose.
# It does what you would type yourself: git pull, then docker compose up -d --build for the compose
# file that is running here. Your data stays: it lies in the volumes, not in the program.
# It stops without changing anything when files of KORA were changed by hand in this folder.
set -eu
cd "$(dirname "$0")"
here=$(pwd -P)

say() { printf '%s\n' "$*"; }
die() { printf 'update: %s\n' "$*" >&2; exit 1; }
version() { sed -n 's/^__version__ = "\(.*\)"$/\1/p' kora/__init__.py 2>/dev/null | head -n 1; }

command -v git >/dev/null 2>&1 || die "git is not installed"
[ -d .git ] || die "this folder is no git checkout; download the new version the way you got this one"

old=$(version)
branch=$(git rev-parse --abbrev-ref HEAD)
[ "$branch" != "HEAD" ] || die "this folder is on no branch (a single commit was checked out); run: git checkout main"
git fetch --quiet origin "$branch" || die "the repository is not reachable"
behind=$(git rev-list --count "HEAD..origin/$branch")
new=$(git show "origin/$branch:kora/__init__.py" 2>/dev/null | sed -n 's/^__version__ = "\(.*\)"$/\1/p' | head -n 1)

if [ "$behind" = "0" ]; then
  say "KORA $old is up to date."
  exit 0
fi
if [ "$new" = "$old" ]; then
  say "A newer build of KORA $old is available ($behind changes)."
else
  say "KORA $old runs here, $new is available ($behind changes)."
fi
[ "${1:-}" != "--check" ] || exit 0

# files of KORA that were changed by hand would be lost or would stop the pull: say so and change nothing
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  git status --short --untracked-files=no >&2
  die "the files above were changed in this folder. Undo the changes (git checkout -- <file>) or keep them elsewhere, then run the update again"
fi

command -v docker >/dev/null 2>&1 || die "docker is not installed; update with: git pull, then start KORA again"
docker compose version >/dev/null 2>&1 || die "docker compose is not available"

# which compose project runs from this folder: its name and its files, read from the running containers
one=$(docker ps --filter "label=com.docker.compose.project.working_dir=$here" --format '{{.ID}}' | head -n 1)
if [ -n "$one" ]; then
  project=$(docker inspect --format '{{ index .Config.Labels "com.docker.compose.project" }}' "$one")
  files=$(docker inspect --format '{{ index .Config.Labels "com.docker.compose.project.config_files" }}' "$one")
else
  project=""
  files=""
fi
if [ -z "$files" ]; then
  [ -n "${KORA_COMPOSE_FILE:-}" ] || die "no running KORA was found for this folder. Start it first, or name the file: KORA_COMPOSE_FILE=compose.company.yml ./update.sh"
  files=$KORA_COMPOSE_FILE
fi
set --
old_ifs=$IFS
IFS=,
for f in $files; do set -- "$@" -f "$f"; done
IFS=$old_ifs
[ -z "$project" ] || set -- -p "$project" "$@"

# KORA was started on another port with KORA_PORT=... in front of the command: keep that port
if [ -z "${KORA_PORT:-}" ] && [ -n "$project" ] && ! grep -qs '^KORA_PORT=' .env; then
  box=$(docker ps --filter "label=com.docker.compose.project=$project" --filter "label=com.docker.compose.service=kora" --format '{{.ID}}' | head -n 1)
  port=$([ -z "$box" ] || docker port "$box" 8080/tcp 2>/dev/null | sed -n 's/.*:\([0-9][0-9]*\)$/\1/p' | head -n 1)
  if [ -n "$port" ]; then
    KORA_PORT=$port
    export KORA_PORT
  fi
fi

git merge --quiet --ff-only "origin/$branch" || die "the new version could not be applied to this folder"
say "Building KORA $new and starting it. This takes a few minutes ..."
if ! docker compose "$@" up -d --build; then
  die "the start failed. The files are at $new; look at: docker compose $* logs"
fi

# wait until the service answers
i=0
while [ "$i" -lt 60 ]; do
  state=$(docker compose "$@" ps --format '{{.Service}} {{.Health}}' 2>/dev/null | sed -n 's/^kora //p' | head -n 1)
  [ "$state" != "healthy" ] || break
  i=$((i + 1))
  sleep 3
done
if [ "${state:-}" = "healthy" ]; then
  say "KORA $new is running."
else
  say "KORA $new was started, but it does not answer yet. Look at: docker compose $* logs kora"
  exit 1
fi
