#!/usr/bin/env bash
# The local copy of the server's real data in dev-data/ (made by scripts/pull-data.sh), and the dev
# stack that runs on it (docker-compose.dev.yml) for anyone not using devserver.
#
# ONE-WAY: nothing here connects to the server or writes to it. This only touches dev-data/ and the
# containers that use dev-data/current. The default stack (compose.yaml: its `data` volume, port 8088
# or PORT) is never touched.
#
#   scripts/dev.sh up | down | logs [service]   the dev stack with plain docker compose (http://localhost:8089,
#                                               REALDATA_PORT); with devserver: devserver up | down | logs
#   scripts/dev.sh reset            throw away everything done to the copy (migrations included) and go back
#                                   to the data as pulled, without pulling again; a running stack is restarted
#   scripts/dev.sh reset --previous the same, but back to the pull before the last one
#   scripts/dev.sh clone-from <worktree>  use the data pulled in another worktree of this repo
#   scripts/dev.sh login [--new]    how to sign in; --new signs everyone out and gives dev a new password
set -euo pipefail

ROOT=$(cd -P "$(dirname "$0")/.." && pwd)
DEV_DATA=$ROOT/dev-data
umask 077 # dev-data holds real personal data and password hashes

say() { printf '%s\n' "$*"; }
die() { printf 'dev.sh: %s\n' "$*" >&2; exit 1; }

compose() { docker compose --project-directory "$ROOT" -f "$ROOT/docker-compose.dev.yml" "$@"; }

pulled_setting() { # a value from dev-data/current/.pulled (written by pull-data.sh)
	[ -f "$DEV_DATA/current/.pulled" ] && sed -n "s/^$1=//p" "$DEV_DATA/current/.pulled" | tail -n 1 || true
}

# The containers that have dev-data/current mounted, whichever stack they belong to (plain compose
# or devserver's), api first: nginx in web will not start while it cannot resolve api.
users_of_current() {
	command -v docker >/dev/null || return 0
	docker ps --filter "volume=$DEV_DATA/current" --format '{{.Label "com.docker.compose.service"}} {{.ID}}' 2>/dev/null |
		sort | awk '{ print $2 }'
}

# Copy a folder as cheaply as the filesystem allows: an APFS clone on macOS (no extra space until
# something changes), a reflink where Linux supports it, else a plain copy.
clone_dir() { # clone_dir <from> <to>
	cp -c -Rp "$1" "$2" 2>/dev/null && return 0
	rm -rf "$2"
	cp -a --reflink=auto "$1" "$2" 2>/dev/null && return 0
	rm -rf "$2"
	cp -Rp "$1" "$2"
}

# Make dev-data/current a fresh working copy of dev-data/pulled, stopping whatever runs on it first
# and starting it again after (its migrations then run again on the fresh copy).
reset_current() {
	[ -d "$DEV_DATA/pulled" ] || die "nothing has been pulled yet: run scripts/pull-data.sh <ssh-target> first"
	rm -rf "$DEV_DATA/.current.new" "$DEV_DATA/.current.old"
	clone_dir "$DEV_DATA/pulled" "$DEV_DATA/.current.new"
	local running
	running=$(users_of_current)
	if [ -n "$running" ]; then
		say "Stopping the dev stack while its data is replaced..."
		# shellcheck disable=SC2086 # container IDs
		docker stop $running >/dev/null
	fi
	trap '' INT TERM # the two renames belong together
	[ ! -d "$DEV_DATA/current" ] || mv "$DEV_DATA/current" "$DEV_DATA/.current.old"
	mv "$DEV_DATA/.current.new" "$DEV_DATA/current"
	trap - INT TERM
	rm -rf "$DEV_DATA/.current.old"
	if [ -n "$running" ]; then
		# shellcheck disable=SC2086
		docker start $running >/dev/null
		say "Started it again on the fresh copy; it runs its migrations as it starts."
	fi
}

need_current() {
	[ -d "$DEV_DATA/current" ] || reset_current
}

cmd=${1:-}
[ $# -gt 0 ] && shift
case $cmd in
up)
	need_current
	compose up --detach --build --wait "$@"
	say "The copy of real data: http://localhost:${REALDATA_PORT:-8089}  (sign in: scripts/dev.sh login)"
	;;
down) compose down "$@" ;;
logs) compose logs --follow "$@" ;;
reset)
	case ${1:-} in
	'') ;;
	--previous) [ -d "$DEV_DATA/previous" ] || die "there is no previous pull to go back to" ;;
	*) die "reset takes no arguments other than --previous" ;;
	esac
	if [ "${1:-}" = --previous ]; then
		trap '' INT TERM
		mv "$DEV_DATA/pulled" "$DEV_DATA/.pulled.swap"
		mv "$DEV_DATA/previous" "$DEV_DATA/pulled"
		mv "$DEV_DATA/.pulled.swap" "$DEV_DATA/previous"
		trap - INT TERM
		say "Swapped dev-data/pulled and dev-data/previous."
	fi
	reset_current
	say "dev-data/current is a fresh copy of the data as pulled ($(pulled_setting pulled_at), from $(pulled_setting source))."
	;;
clone-from)
	[ $# = 1 ] || die "usage: scripts/dev.sh clone-from <path of another worktree>"
	from=$(cd -P "$1" 2>/dev/null && pwd) || die "no folder $1"
	[ -d "$from/dev-data/pulled" ] || die "$from has no pulled data (dev-data/pulled)"
	[ "$from" != "$ROOT" ] || die "that is this worktree"
	mkdir -p "$DEV_DATA"
	chmod 700 "$DEV_DATA"
	rm -rf "$DEV_DATA/.pulled.new"
	clone_dir "$from/dev-data/pulled" "$DEV_DATA/.pulled.new"
	trap '' INT TERM
	rm -rf "$DEV_DATA/previous"
	[ ! -d "$DEV_DATA/pulled" ] || mv "$DEV_DATA/pulled" "$DEV_DATA/previous"
	mv "$DEV_DATA/.pulled.new" "$DEV_DATA/pulled"
	trap - INT TERM
	reset_current
	say "Copied the data pulled in $from ($(pulled_setting pulled_at)) into dev-data/current."
	;;
login)
	case ${1:-} in
	'')
		[ -f "$DEV_DATA/current/.dev-login" ] || die "no copy yet: run scripts/pull-data.sh <ssh-target> first"
		say "Sign in as dev, with the password in $DEV_DATA/current/.dev-login"
		;;
	--new)
		[ -d "$DEV_DATA/current" ] || die "no copy yet: run scripts/pull-data.sh <ssh-target> first"
		api=$(docker ps --filter "volume=$DEV_DATA/current" --filter label=com.docker.compose.service=api --format '{{.ID}}' 2>/dev/null | head -n 1 || true)
		if [ -n "$api" ]; then # SQLite must not be written from both sides of Docker's file sharing at once
			docker exec "$api" python manage.py prepare_dev_copy --i-know-this-is-a-copy
		else
			(cd "$ROOT/backend" && env -u MCP_TOKEN -u DEBUG -u PUBLIC_URL DATA_DIR="$DEV_DATA/current" SECRET_KEY=dev-sh-not-secret \
				uv run --frozen --quiet python manage.py prepare_dev_copy --i-know-this-is-a-copy)
		fi
		say "(scripts/dev.sh reset brings back the password as pulled, in dev-data/pulled/.dev-login.)"
		;;
	*) die "login takes no arguments other than --new" ;;
	esac
	;;
*)
	sed -n '2,/^set -euo/p' "$0" | sed '$d; s/^# \{0,1\}//' >&2
	exit 2
	;;
esac
