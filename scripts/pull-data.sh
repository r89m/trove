#!/usr/bin/env bash
# Pulls a consistent copy of the server's data (database and photos) into dev-data/, for developing
# and testing on real data with scripts/dev.sh.
#
# ONE-WAY: this only ever reads from the server. There is no command, flag or code path here that
# writes to it. The only thing it does there besides reading is create one temporary file inside the
# api container (/tmp/trove-pull-*.sqlite3, the database snapshot) and delete it again. Everything it
# changes is on this machine, in dev-data/.
#
#   scripts/pull-data.sh <ssh-target>             e.g. root@tower
#   scripts/pull-data.sh --dry-run <ssh-target>   what would be fetched (row counts, photo sizes); nothing is written
#   scripts/pull-data.sh local                    the "server" is this machine's docker (testing)
#
# Settings, from the environment or from scripts/.pull-data.env (KEY=value lines, git-ignored):
#   TROVE_SSH        the ssh target, when not given as the argument
#   TROVE_CONTAINER  the server's api container (default trove-api-1)
#   TROVE_SSH_OPTS   extra ssh options, e.g. "-p 2222 -i ~/.ssh/tower"
#   TROVE_DOCKER     the docker command on the server (default docker; e.g. "sudo docker")
#
# What it does: snapshots the database with SQLite's online backup API inside the api container,
# checks it, streams it and the photos (/data/media) over the one ssh connection, checks them again
# here, signs everyone out of the copy and adds a local superuser `dev` (prepare_dev_copy), then puts
# it in place: dev-data/pulled (the data as pulled, never run on), dev-data/current (a working copy
# of it, what docker-compose.dev.yml runs on) and dev-data/previous (the pull before). A dev stack
# running on the copy is stopped for the swap and started again afterwards. A pull that fails or is
# interrupted leaves dev-data/ as it was.
set -euo pipefail

ROOT=$(cd -P "$(dirname "$0")/.." && pwd)
DEV_DATA=$ROOT/dev-data
DEV_SH=$ROOT/scripts/dev.sh
ENV_FILE=$ROOT/scripts/.pull-data.env
umask 077 # the copy holds real personal data and password hashes

say() { printf '%s\n' "$*"; }
warn() { printf 'pull-data: %s\n' "$*" >&2; }
die() { warn "$*"; exit 1; }
usage() { sed -n '2,/^set -euo/p' "$0" | sed '$d; s/^# \{0,1\}//' >&2; exit 2; }

env_file_setting() { # a value from scripts/.pull-data.env, without sourcing it
	[ -f "$ENV_FILE" ] && sed -n "s/^$1=//p" "$ENV_FILE" | tail -n 1 | sed "s/^[\"']//; s/[\"']\$//" || true
}

DRY_RUN=""
TARGET=""
while [ $# -gt 0 ]; do
	case $1 in
	--dry-run | -n) DRY_RUN=1 ;;
	-h | --help) usage ;;
	-*) warn "unknown option $1"; usage ;;
	*) [ -z "$TARGET" ] || { warn "only one ssh target, please"; usage; }; TARGET=$1 ;;
	esac
	shift
done
TARGET=${TARGET:-${TROVE_SSH:-$(env_file_setting TROVE_SSH)}}
CONTAINER=${TROVE_CONTAINER:-$(env_file_setting TROVE_CONTAINER)}
CONTAINER=${CONTAINER:-trove-api-1}
SSH_OPTS=${TROVE_SSH_OPTS:-$(env_file_setting TROVE_SSH_OPTS)}
DOCKER=${TROVE_DOCKER:-$(env_file_setting TROVE_DOCKER)}
DOCKER=${DOCKER:-docker}

[ -n "$TARGET" ] || { warn "say which server: scripts/pull-data.sh <ssh-target>, or set TROVE_SSH"; usage; }
case $TARGET in -* | *[[:space:]]*) die "not an ssh target: '$TARGET'" ;; esac
case $CONTAINER in '' | *[!A-Za-z0-9_.-]*) die "not a container name: '$CONTAINER'" ;; esac
command -v sqlite3 >/dev/null || die "needs the sqlite3 command line tool on this machine"
if [ -z "$DRY_RUN" ]; then
	command -v uv >/dev/null || die "needs uv on this machine (see Develop in the README), to prepare the copy"
fi

# --- Running commands on the server: over one shared ssh connection, or locally for "local". ---
SSH_CTL=""
SSH_ARGS=()
if [ "$TARGET" != local ]; then
	# A short path: macOS limits socket paths to 104 bytes, and $TMPDIR is long there.
	SSH_CTL=$(mktemp -d /tmp/trove-ssh.XXXXXX)
	SSH_ARGS=(-o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=15 -o ServerAliveCountMax=4
		-o ControlMaster=auto -o "ControlPath=$SSH_CTL/%C" -o ControlPersist=120)
	if [ -n "$SSH_OPTS" ]; then
		read -r -a extra <<<"$SSH_OPTS"
		SSH_ARGS+=("${extra[@]}")
	fi
fi

remote() { # remote <command line>: run it on the server, reading stdin and writing stdout
	if [ "$TARGET" = local ]; then
		sh -c "$1"
	else
		ssh "${SSH_ARGS[@]}" -- "$TARGET" "$1"
	fi
}
in_container() { printf "%s exec %s '%s' %s" "$DOCKER" "$1" "$CONTAINER" "$2"; } # in_container <exec flags> <command>

where() { if [ "$TARGET" = local ]; then echo "this machine"; else echo "$TARGET"; fi; }

# --- Cleanup: whatever happens, remove the snapshot on the server and any half-made copy here. ---
REMOTE_TMP=""
INCOMING=""
LOCKED=""
ERR=""
cleanup() {
	local status=$?
	trap '' INT TERM
	[ -z "$ERR" ] || rm -f "$ERR"
	if [ -n "$REMOTE_TMP" ]; then
		remote "$(in_container "" "rm -f '$REMOTE_TMP'")" </dev/null >/dev/null 2>&1 ||
			warn "could not remove $REMOTE_TMP inside $CONTAINER (the next pull removes it, as does recreating the container)"
	fi
	if [ -n "$INCOMING" ]; then
		rm -rf "$INCOMING"
		[ "$status" = 0 ] || warn "nothing was changed in dev-data/."
	fi
	[ -z "$LOCKED" ] || rm -rf "$DEV_DATA/.pull.lock"
	if [ -n "$SSH_CTL" ]; then
		ssh "${SSH_ARGS[@]}" -O exit -- "$TARGET" >/dev/null 2>&1 || true
		rm -rf "$SSH_CTL"
	fi
}
trap cleanup EXIT
trap 'warn "interrupted"; exit 130' INT
trap 'warn "terminated"; exit 143' TERM

# --- Is the server there, and its api container running? ---
ERR=$(mktemp "${TMPDIR:-/tmp}/trove-pull-err.XXXXXX")
status=0
names=$(remote "$DOCKER ps --format '{{.Names}}'" </dev/null 2>"$ERR") || status=$?
if [ "$status" != 0 ]; then
	if [ "$TARGET" != local ] && [ "$status" = 255 ]; then
		sed 's/^/    /' "$ERR" >&2
		die "cannot reach $TARGET over ssh (see above). Check the address, and that 'ssh $TARGET' works without a password prompt (an ssh key: see the README)."
	elif grep -qi 'permission denied' "$ERR"; then
		sed 's/^/    /' "$ERR" >&2
		die "docker on $(where) refused: permission denied. Use a user in the docker group (root on Unraid), or set TROVE_DOCKER=\"sudo docker\"."
	elif [ "$status" = 127 ] || grep -qi 'not found' "$ERR"; then
		die "there is no '$DOCKER' command on $(where). Set TROVE_DOCKER to its full path."
	else
		sed 's/^/    /' "$ERR" >&2
		die "could not list the containers on $(where) (see above)"
	fi
fi
if ! printf '%s\n' "$names" | grep -qFx "$CONTAINER"; then
	others=$(printf '%s\n' "$names" | grep -i -e trove -e api | paste -sd ' ' - || true)
	die "no running container called $CONTAINER on $(where).${others:+ Running there: $others.} Set TROVE_CONTAINER to the api container's name."
fi

# --- What is there: row counts and photo sizes, read-only. ---
INFO_PY='
import os, sqlite3
db, media = "/data/db.sqlite3", "/data/media"
tables = {"locations": "inventory_location", "boxes": "inventory_box", "items": "inventory_item",
          "photos": "inventory_photo", "share_links": "inventory_sharelink", "users": "auth_user",
          "sessions": "django_session"}
if os.path.exists(db):
    print("db_bytes=%d" % sum(os.path.getsize(p) for p in (db, db + "-wal") if os.path.exists(p)))
    con = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
    have = {r[0] for r in con.execute("select name from sqlite_master where type = ?", ("table",))}
    for key, table in tables.items():
        print("%s=%s" % (key, con.execute("select count(*) from %s" % table).fetchone()[0] if table in have else "-"))
    con.close()
files = size = 0
for parent, _, names in os.walk(media):
    for name in names:
        files += 1
        size += os.path.getsize(os.path.join(parent, name))
print("media=%s" % ("yes" if os.path.isdir(media) else "no"))
print("media_files=%d" % files)
print("media_bytes=%d" % size)
'
INFO=$(printf '%s' "$INFO_PY" | remote "$(in_container -i "python -")" 2>"$ERR") || {
	sed 's/^/    /' "$ERR" >&2
	die "could not read the data in $CONTAINER (see above)"
}
info() { printf '%s\n' "$INFO" | sed -n "s/^$1=//p"; }
[ -n "$(info db_bytes)" ] || die "$CONTAINER has no database at /data/db.sqlite3 yet: nothing to pull"

PUBLIC_URL=$(remote "$(in_container "" "printenv PUBLIC_URL")" </dev/null 2>/dev/null) || PUBLIC_URL=""
case $PUBLIC_URL in
http://?* | https://?*) case $PUBLIC_URL in *[[:space:]]*) die "the server's PUBLIC_URL looks wrong" ;; esac ;;
*) die "$CONTAINER has no PUBLIC_URL set" ;;
esac

human() { # bytes -> e.g. 12.3 MB
	awk -v b="$1" 'BEGIN { split("B kB MB GB TB", u); i = 1; while (b >= 1000 && i < 5) { b /= 1000; i++ } printf (i == 1 ? "%d %s" : "%.1f %s"), b, u[i] }'
}
say "On $(where), in $CONTAINER (PUBLIC_URL $PUBLIC_URL):"
say "  database   $(human "$(info db_bytes)"): $(info locations) locations, $(info boxes) boxes, $(info items) items, $(info photos) photos, $(info share_links) share links, $(info users) users, $(info sessions) sessions"
if [ "$(info media)" = yes ]; then
	say "  photos     $(info media_files) files, $(human "$(info media_bytes)") in /data/media"
else
	say "  photos     none yet (no /data/media)"
fi
if [ -n "$DRY_RUN" ]; then
	say "Dry run: nothing was fetched or written."
	exit 0
fi

# --- Room for it here: the download, plus a full copy for current/ where clones are not possible. ---
mkdir -p "$DEV_DATA"
chmod 700 "$DEV_DATA"
need_kb=$((($(info db_bytes) + $(info media_bytes)) * 2 / 1024 + 65536))
free_kb=$(df -Pk "$DEV_DATA" | awk 'NR == 2 { print $4 }')
[ "$free_kb" -ge "$need_kb" ] || die "not enough disk space in $DEV_DATA: needs about $(human $((need_kb * 1024))), has $(human $((free_kb * 1024)))"

# --- One pull at a time (mkdir is atomic). ---
if ! mkdir "$DEV_DATA/.pull.lock" 2>/dev/null; then
	pid=$(cat "$DEV_DATA/.pull.lock/pid" 2>/dev/null || true)
	if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then die "another pull is running (pid $pid)"; fi
	rm -rf "$DEV_DATA/.pull.lock"
	mkdir "$DEV_DATA/.pull.lock"
fi
LOCKED=1
echo $$ >"$DEV_DATA/.pull.lock/pid"
rm -rf "$DEV_DATA"/.incoming.* # left by a pull that was killed outright
INCOMING=$(mktemp -d "$DEV_DATA/.incoming.XXXXXX")

# --- The database: a snapshot made with SQLite's online backup API, inside the container. ---
# Consistent however busy the app is (it never copies the live db.sqlite3 or its -wal file), and
# integrity-checked before it leaves the server.
BACKUP_PY='
import glob, hashlib, os, sqlite3, sys, time
db, tmp = "/data/db.sqlite3", sys.argv[1]
os.umask(0o077)
for old in glob.glob("/tmp/trove-pull-*.sqlite3"):  # only ever our own, left by a pull that was killed
    if os.path.getmtime(old) < time.time() - 3600:
        os.remove(old)
if os.path.exists(tmp):
    sys.exit(tmp + " already exists")
try:
    src = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
    dst = sqlite3.connect(tmp)
    src.backup(dst)  # in one step, so one consistent snapshot
    src.close()
    dst.execute("PRAGMA journal_mode=DELETE")  # one self-contained file
    result = dst.execute("PRAGMA integrity_check").fetchone()[0]
    dst.close()
    if result != "ok":
        sys.exit("the integrity check of the snapshot failed: " + result)
    digest = hashlib.sha256()
    with open(tmp, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    print("bytes=%d" % os.path.getsize(tmp))
    print("sha256=" + digest.hexdigest())
except BaseException:
    if os.path.exists(tmp):
        os.remove(tmp)
    raise
'
REMOTE_TMP=/tmp/trove-pull-$(date +%Y%m%d%H%M%S)-$$.sqlite3
say "Taking a snapshot of the database..."
SNAP=$(printf '%s' "$BACKUP_PY" | remote "$(in_container -i "python - '$REMOTE_TMP'")" 2>"$ERR") || {
	sed 's/^/    /' "$ERR" >&2
	die "the snapshot failed on the server (see above)"
}
snap() { printf '%s\n' "$SNAP" | sed -n "s/^$1=//p"; }
sha256() { if command -v sha256sum >/dev/null; then sha256sum "$1"; else shasum -a 256 "$1"; fi | awk '{ print $1 }'; }

say "Fetching it ($(human "$(snap bytes)"))..."
remote "$(in_container "" "cat '$REMOTE_TMP'")" </dev/null >"$INCOMING/db.sqlite3" 2>"$ERR" || {
	sed 's/^/    /' "$ERR" >&2
	die "fetching the snapshot failed"
}
remote "$(in_container "" "rm -f '$REMOTE_TMP'")" </dev/null >/dev/null 2>&1 && REMOTE_TMP=""
[ "$(sha256 "$INCOMING/db.sqlite3")" = "$(snap sha256)" ] || die "the database arrived damaged (its checksum differs); try again"

# --- The photos: /data/media as a tar stream, straight from the container. ---
if [ "$(info media)" = yes ]; then
	say "Fetching the photos ($(info media_files) files, $(human "$(info media_bytes)"))..."
	remote "$(in_container "" "tar -C /data -cf - media")" </dev/null 2>"$ERR" | tar -C "$INCOMING" -xf - || {
		sed 's/^/    /' "$ERR" >&2
		die "fetching the photos failed (see above)"
	}
else
	mkdir "$INCOMING/media"
fi

# --- Check it here too. ---
db=$INCOMING/db.sqlite3
q() { sqlite3 -batch -noheader "$db" "$1"; }
[ "$(q 'PRAGMA integrity_check')" = ok ] || die "the copied database fails its integrity check"
[ "$(q "select count(*) from sqlite_master where type = 'table' and name = 'inventory_box'")" = 1 ] ||
	die "the copied database has no inventory tables: is $CONTAINER really Trove's api container?"
photo_rows=$(q 'select count(*) from inventory_photo')
missing=0
while IFS= read -r image; do
	[ -f "$INCOMING/media/$image" ] || missing=$((missing + 1))
done < <(q 'select image from inventory_photo')
media_files=$(find "$INCOMING/media" -type f | wc -l | tr -d ' ')
sessions=$(q 'select count(*) from django_session')

# --- Make the copy safe to play with: nobody signed in, and a local-only `dev` superuser. ---
say "Signing everyone out of the copy and adding the local user dev..."
(cd "$ROOT/backend" && env -u MCP_TOKEN -u DEBUG -u PUBLIC_URL DATA_DIR="$INCOMING" SECRET_KEY=pull-data-not-secret \
	uv run --frozen --quiet python manage.py prepare_dev_copy --i-know-this-is-a-copy \
	--password-file "$INCOMING/.dev-login") >/dev/null || die "preparing the copy failed (see above)"
[ "$(q 'PRAGMA integrity_check')" = ok ] || die "the database fails its integrity check after preparing it"
q 'PRAGMA journal_mode=DELETE' >/dev/null # back to one self-contained file (the app turns WAL on again)
rm -f "$db-shm" # left by macOS's sqlite3, which keeps WAL files around

{
	echo "pulled_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
	echo "source=$TARGET:$CONTAINER"
	echo "public_url=$PUBLIC_URL"
	echo "db_sha256=$(snap sha256)"
	for key in locations boxes items photos share_links users; do echo "$key=$(info "$key")"; done
	echo "media_files=$media_files"
	echo "sessions_removed=$sessions"
} >"$INCOMING/.pulled"

# --- Swap it in. Nothing above touched pulled/, current/ or previous/. ---
trap '' INT TERM # these renames belong together
rm -rf "$DEV_DATA/previous"
[ ! -d "$DEV_DATA/pulled" ] || mv "$DEV_DATA/pulled" "$DEV_DATA/previous"
mv "$INCOMING" "$DEV_DATA/pulled"
INCOMING=""
trap 'warn "interrupted"; exit 130' INT
trap 'warn "terminated"; exit 143' TERM
# current/ becomes a working copy of it; a dev stack running on current/ is stopped and started again.
"$DEV_SH" reset

# --- Summary. ---
q2() { sqlite3 -batch -noheader "$DEV_DATA/current/db.sqlite3" "$1"; }
say ""
say "Pulled from $(where) ($CONTAINER) into $DEV_DATA/current:"
say "  $(q2 'select count(*) from inventory_location') locations, $(q2 'select count(*) from inventory_box') boxes, $(q2 'select count(*) from inventory_item') items, $(q2 'select count(*) from inventory_sharelink') share links"
say "  $photo_rows photos, $media_files files in media/$([ "$missing" = 0 ] || printf ' (%s photo(s) whose file is missing on the server too)' "$missing")"
say "  $(q2 'select count(*) from auth_user') users, including dev; $sessions session(s) removed, so the copy has nobody signed in"
say "  PUBLIC_URL $PUBLIC_URL (QR codes and links on labels point at the real server)"
say "  dev-data/pulled is the data as pulled; dev-data/previous the pull before. Neither is ever run on."
say ""
say "Run the working tree on it:  devserver up   (or without devserver: scripts/dev.sh up, then http://localhost:${REALDATA_PORT:-8089})"
say "Sign in as dev using the password in dev-data/current/.dev-login"
say "Back to the data as pulled at any time:  scripts/dev.sh reset"
