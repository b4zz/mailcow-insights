#!/bin/sh
# Updates mailcow-insights to the newest released version (the highest tag like 26.12.1) in its git repository.
#
#   ./update.sh            update, then apply it (install.sh, restarts only what changed)
#   ./update.sh --check    only say whether an update is available (exit 0: up to date, 3: update available)
#   ./update.sh --force    apply even when already up to date (re-runs install.sh and restarts everything)
#   ./update.sh --main     take the newest changes instead, released or not (also after --check or --force)
#
# Keeps .env, secrets/, data/ and state/ as they are. Settings added in a new version are appended to .env
# with their default from .env.example. Refuses to update over local changes to tracked files.
set -eu

MAILCOW=/opt/mailcow-dockerized
MODE=update
FOLLOW=release
case "${1:-} ${2:-}" in "--main "*|*" --main") FOLLOW=main ;; esac
case "${1:-}" in
  ""|--main) ;;
  --check) MODE=check ;;
  --force) MODE=force ;;
  --applied) MODE=applied ;;   # internal: second stage, run by the freshly pulled update.sh
  -h|--help) sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
  *) echo "Unknown option: $1 (try --help)" >&2; exit 2 ;;
esac

case "$MODE ${2:-}" in
  applied*|*" "|*" --main") ;;
  *) echo "Unknown option: $2 (try --help)" >&2; exit 2 ;;
esac

cd "$(dirname "$0")"
if [ ! -d .git ]; then
  echo "$(pwd -P) is not a git checkout; install with git clone to use update.sh." >&2; exit 1
fi
if [ "$MODE" != check ] && [ "$(id -u)" != 0 ]; then
  echo "Run update.sh as root (or use --check)." >&2; exit 1
fi
# The checkout is usually owned by root; let git work on it whoever runs --check.
git config --global --get-all safe.directory 2>/dev/null | grep -qx "$(pwd -P)" ||
  { [ "$(id -u)" = 0 ] && git config --global --add safe.directory "$(pwd -P)"; } || true

# ------------------------------------------------------------ stage 1: fetch and move to the newest release
if [ "$MODE" != applied ]; then
  git fetch -q --tags origin
  OLD=$(git rev-parse HEAD)
  if [ "$FOLLOW" = main ]; then
    NEW=origin/main
  else
    NEW=$(git tag --list '[0-9]*' --sort=-v:refname | grep -E '^[0-9]{2}\.(0[1-9]|1[0-2])\.[1-9][0-9]{0,3}$' | head -n 1 || true)
    if [ -z "$NEW" ]; then
      echo "There is no released version yet. ./update.sh --main takes the newest changes instead."; exit 0
    fi
  fi
  BEHIND=$(git rev-list --count "HEAD..$NEW")

  if [ "$BEHIND" = 0 ] && [ "$MODE" != force ]; then
    echo "mailcow-insights is up to date ($(git describe --tags --match '[0-9]*' --always))."; exit 0
  fi
  if [ "$MODE" = check ]; then
    [ "$BEHIND" != 0 ] || { echo "mailcow-insights is up to date."; exit 0; }
    echo "$NEW is available, with $BEHIND change(s):"
    git log --format='  %h %cs %s' "HEAD..$NEW"
    exit 3
  fi
  if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    echo "Local changes to these files would be overwritten; commit, stash or revert them first:" >&2
    git status --short --untracked-files=no >&2
    exit 1
  fi
  if [ "$BEHIND" != 0 ]; then
    echo "Updating from $(git describe --tags --match '[0-9]*' --always) to $NEW:"
    git log --format='  %h %cs %s' "HEAD..$NEW"
    git merge -q --ff-only "$NEW" || {
      echo "Your copy has commits that are not in $NEW; update it by hand." >&2; exit 1; }
  fi
  # Continue with the update.sh that just arrived, so a changed update procedure applies at once.
  [ "$MODE" = force ] && OLD=force
  exec "./update.sh" --applied "$OLD"
fi

# ------------------------------------------------------------ stage 2: apply
OLD=${2:-force}
changed() {
  # true if any path under the given prefixes changed since $OLD (always true with --force)
  [ "$OLD" = force ] && return 0
  git diff --name-only "$OLD" HEAD -- "$@" | grep -q .
}

# New settings: append any key from .env.example that .env does not have yet (HOME_COUNTRY has no safe
# default, so install.sh asks for it instead).
if [ -f .env ]; then
  ADDED=""
  for key in $(grep -E '^[A-Z_]+=' .env.example | cut -d= -f1); do
    [ "$key" = HOME_COUNTRY ] && continue
    if ! grep -q "^$key=" .env; then
      [ -n "$ADDED" ] || printf '\n# Added by update.sh %s\n' "$(date +%F)" >> .env
      grep "^$key=" .env.example >> .env
      ADDED="$ADDED $key"
    fi
  done
  [ -z "$ADDED" ] || echo "New settings added to .env with their defaults:$ADDED (see .env.example)"
fi

# Newer pinned images, then install.sh: units, nginx include, Apps menu, dashboards, and `up -d`, which
# recreates containers whose image or compose settings changed.
docker compose pull -q
./install.sh

# Code and configuration are bind-mounted, so containers do not notice new files by themselves.
RESTART=""
changed app/ && RESTART="$RESTART app notifier"
changed bans/ && RESTART="$RESTART bans"
changed relay/ && RESTART="$RESTART docker-relay rspamd-metrics"
changed vector/ && RESTART="$RESTART vector"
changed victoriametrics/ && RESTART="$RESTART victoriametrics"
changed grafana/ && RESTART="$RESTART grafana"
if [ -n "$RESTART" ]; then
  # shellcheck disable=SC2086
  docker compose restart $RESTART
fi
# mailcow's php-fpm caches PHP files for good, so a new auth check needs a restart there.
if changed mailcow/auth.php; then
  (cd "$MAILCOW" && docker compose restart php-fpm-mailcow)
fi

echo "mailcow-insights updated to $(git describe --tags --match '[0-9]*' --always)."
