#!/bin/sh
# sh tests/update.sh: update.sh goes to released versions only, on a branch or not. Uses made-up git repositories.
set -eu
HERE=$(cd "$(dirname "$0")/.." && pwd -P); T=$(cd "$(mktemp -d)" && pwd -P); trap 'rm -rf "$T"' EXIT
export GIT_CONFIG_GLOBAL="$T/gitconfig" GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@example.org GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@example.org
mkdir "$T/bin"; printf '#!/bin/sh\necho 0\n' > "$T/bin/id"; chmod +x "$T/bin/id"; PATH="$T/bin:$PATH"      # it asks whether it is root
fail() { echo "FAILED: $*" >&2; exit 1; }
up() { git -C "$T/up" "$@" >/dev/null; }
# update.sh goes on with the update.sh that just arrived; here that one only says so.
release() { printf '#!/bin/sh\necho "applied %s: $*"\n' "$1" > "$T/up/update.sh"; chmod +x "$T/up/update.sh"; up commit -qam "$1"; }
check() { C=0; O=$(cd "$T/$1" && shift && ./update.sh "$@" 2>&1) || C=$?; }
want() { [ "$C" = "$1" ] || fail "$3: exit code $C: $O"; case "$O" in *"$2"*) ;; *) fail "$3: $O" ;; esac; }

git init -q -b main "$T/up"; cp "$HERE/update.sh" "$T/up/"; chmod +x "$T/up/update.sh"; up add .; up commit -qm one
git clone -q "$T/up" "$T/copy" 2>/dev/null
check copy --check;            want 0 "no released version" "without a release"
up tag 26.12.9;              check copy --check; want 0 "up to date" "the newest release"
git clone -q --branch 26.12.9 "$T/up" "$T/tagged" 2>/dev/null
release new
check copy --check;            want 0 "up to date" "a commit is not a release"
check copy --check --main;     want 3 "origin/main is available" "--check --main"
check copy --main --nonsense;  want 2 "Unknown option" "a second option that does not exist"
up tag 26.12.10; up tag v9.0.0; up tag 2027.01.1; up tag 27.1.1; up tag 27.13.1; up tag 27.01.1-test
check copy --check;            want 3 "26.12.10 is available" "a new release"
echo "# mine" >> "$T/copy/update.sh"
check copy;                    want 1 "Local changes" "changed files"
git -C "$T/copy" checkout -q update.sh
check copy;                    want 0 "applied new: --applied" "the update"
[ "$(git -C "$T/copy" tag --points-at HEAD --list '26*')" = 26.12.10 ] || fail "not at the release"
check tagged;                  want 0 "applied new: --applied" "the update of a copy without a branch"
git clone -q "$T/up" "$T/own" 2>/dev/null; git -C "$T/own" reset -q --hard 26.12.9; git -C "$T/own" commit -q --allow-empty -m mine
check own;                     want 1 "commits that are not in" "own commits"
cp "$HERE/update.sh" "$T/copy/"      # the real one again
up tag 27.01.1 26.12.9; check copy --check; want 0 "up to date" "a tag on an older commit"
up commit -q --allow-empty -m january; up tag 27.01.2
check copy --check;            want 3 "27.01.2 is available" "a new year"
mv "$T/up" "$T/gone"
check own --check;             [ "$C" != 0 ] || fail "an unreachable repository went unnoticed"
echo "update: ok"
