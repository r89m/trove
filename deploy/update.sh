#!/usr/bin/env bash
# Brings the stack up to date with the images published from main.
#
#   ./update.sh            pull; if anything changed: back up the database, restart, check it answers
#
# Says nothing and exits 0 when there is nothing to do, so it suits a timer (see trove-update.timer)
# as well as running by hand. Settings come from .env next to this file; see .env.example.
# Optional environment: KEEP_BACKUPS (default 14, also read from .env), WAIT_TIMEOUT (seconds the new
# containers get to become healthy, default 300).
set -euo pipefail

cd -P "$(dirname "$0")"
umask 077 # backups hold the whole inventory, including password hashes

BACKUP_DIR=backups
LOCK_DIR=.update.lock

log() { printf '%s  %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*"; }
die() { log "ERROR: $*" >&2; exit 1; }

env_setting() { # a value from .env, without sourcing the file
	[ -f .env ] && sed -n "s/^$1=//p" .env | tail -n 1 | tr -d "\"'" || true
}

KEEP_BACKUPS=${KEEP_BACKUPS:-$(env_setting KEEP_BACKUPS)}
KEEP_BACKUPS=${KEEP_BACKUPS:-14}
WAIT_TIMEOUT=${WAIT_TIMEOUT:-300}
case $KEEP_BACKUPS in '' | *[!0-9]* | 0) die "KEEP_BACKUPS must be a whole number of at least 1" ;; esac

# --- One run at a time. mkdir is atomic, and works the same everywhere (no flock on macOS). ---
if ! mkdir "$LOCK_DIR" 2>/dev/null; then
	pid=$(cat "$LOCK_DIR/pid" 2>/dev/null || true)
	if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
		log "Another update is already running (pid $pid); leaving it to finish." >&2
		exit 0
	fi
	log "Removing a stale lock left by an update that did not finish (pid ${pid:-unknown})." >&2
	rm -rf "$LOCK_DIR"
	mkdir "$LOCK_DIR" || die "could not take the lock $PWD/$LOCK_DIR"
fi
echo $$ >"$LOCK_DIR/pid"
trap 'rm -rf "$LOCK_DIR"' EXIT

[ -f .env ] || die "no .env in $PWD (copy .env.example and fill it in)"
docker compose config --quiet || die "compose.yaml or .env is not valid (see above)"

# --- Pull, then compare what is running with what is now there. ---
pull_output=$(docker compose pull --quiet 2>&1) || { printf '%s\n' "$pull_output" >&2; die "docker compose pull failed"; }

label() { # label <image id or ref> <label name>
	docker image inspect --format "{{index .Config.Labels \"$2\"}}" "$1" 2>/dev/null || true
}
short() { [ -n "$1" ] && printf '%.12s' "${1#sha256:}" || printf 'unknown'; }

changes=""     # one line per service that will change
old_revision="" # the commit the api was running, for the rollback advice
old_image=""    # and its image, for that version's tag
unhealthy=""
for service in $(docker compose config --services); do
	# `config --images web` also lists api (web depends on it); compose.yaml names each image <prefix>-<service>.
	want_ref=$(docker compose config --images "$service" | grep -e "-${service}[:@]" | head -n 1)
	[ -n "$want_ref" ] || die "cannot tell which image the $service service uses"
	want_id=$(docker image inspect --format '{{.Id}}' "$want_ref")
	container=$(docker compose ps --quiet "$service" | head -n 1)
	if [ -z "$container" ]; then
		stopped=$(docker compose ps --all --quiet "$service" | head -n 1)
		if [ "$service" = api ] && [ -n "$stopped" ]; then
			old_image=$(docker inspect --format '{{.Image}}' "$stopped")
			old_revision=$(label "$old_image" org.opencontainers.image.revision)
		fi
		changes="$changes$service: not running, starting $(short "$(label "$want_id" org.opencontainers.image.revision)")"$'\n'
		continue
	fi
	have_id=$(docker inspect --format '{{.Image}}' "$container")
	have_hash=$(docker inspect --format '{{index .Config.Labels "com.docker.compose.config-hash"}}' "$container")
	want_hash=$(docker compose config --hash "$service" | awk '{print $2}')
	have_rev=$(label "$have_id" org.opencontainers.image.revision)
	[ "$service" = api ] && old_revision=$have_rev && old_image=$have_id
	if [ "$have_id" != "$want_id" ]; then
		want_rev=$(label "$want_id" org.opencontainers.image.revision)
		line="$service: $(short "${have_rev:-$have_id}") -> $(short "${want_rev:-$want_id}")"
		source=$(label "$want_id" org.opencontainers.image.source)
		if [ -n "$source" ] && [ -n "$have_rev" ] && [ -n "$want_rev" ]; then
			line="$line   $source/compare/$have_rev...$want_rev"
		fi
		changes="$changes$line"$'\n'
	elif [ "$have_hash" != "$want_hash" ]; then
		changes="${changes}$service: settings changed (.env or compose.yaml)"$'\n'
	else
		state=$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$container")
		case $state in healthy | running | starting) ;; *) unhealthy="$unhealthy $service($state)" ;; esac
	fi
done

if [ -z "$changes" ]; then
	if [ -n "$unhealthy" ]; then
		log "Nothing to update, but not everything is well:$unhealthy" >&2
		log "Look at: docker compose ps; docker compose logs --tail 50 api" >&2
		exit 1
	fi
	exit 0 # up to date and healthy: stay quiet
fi

log "Updating:"
printf '%s' "$changes" | sed 's/^/    /'

# --- Back up the database first, with SQLite's online backup API, from inside the api container. ---
backup_py='
import os, sqlite3, sys, tempfile
db = "/data/db.sqlite3"
if not os.path.exists(db):
    sys.exit(3)
with tempfile.TemporaryDirectory() as tmp:
    copy = os.path.join(tmp, "backup.sqlite3")
    src, dst = sqlite3.connect(db, timeout=30), sqlite3.connect(copy)
    with dst:
        src.backup(dst)
    result = dst.execute("PRAGMA integrity_check").fetchone()[0]
    src.close(); dst.close()
    if result != "ok":
        sys.exit("integrity check of the backup failed: " + result)
    with open(copy, "rb") as f:
        sys.stdout.buffer.write(f.read())
'
mkdir -p "$BACKUP_DIR"
backup="$BACKUP_DIR/db-$(date '+%Y%m%d-%H%M%S')-$(short "$old_revision").sqlite3"
if [ -n "$(docker compose ps --quiet api)" ]; then
	backup_cmd=(docker compose exec -T api python -c "$backup_py")
else # api not running: use a one-off container on the same volume
	backup_cmd=(docker compose run --rm --no-deps -T api python -c "$backup_py")
fi
status=0
"${backup_cmd[@]}" >"$backup.part" 2>"$backup.err" || status=$?
[ "$status" = 0 ] || [ "$status" = 3 ] || cat "$backup.err" >&2
rm -f "$backup.err"
if [ "$status" = 3 ]; then
	rm -f "$backup.part"
	backup=""
	log "No database yet, so nothing to back up."
elif [ "$status" != 0 ] || [ ! -s "$backup.part" ]; then
	rm -f "$backup.part"
	die "the database backup failed, so nothing was updated (the new images are pulled; the old containers still run)"
else
	mv "$backup.part" "$backup"
	log "Backed up the database to $PWD/$backup ($(wc -c <"$backup" | tr -d ' ') bytes)."
	# Keep the newest KEEP_BACKUPS (file names sort by date).
	# shellcheck disable=SC2012 # names are our own, without spaces or newlines
	ls -1 "$BACKUP_DIR"/db-*.sqlite3 | sort -r | tail -n "+$((KEEP_BACKUPS + 1))" | while read -r old; do rm -f "$old"; done
fi

# --- Restart on the new images and wait until both containers report healthy. ---
rollback_help() {
	{
		echo
		echo "The update did not come up. What the containers say:"
		docker compose ps --all || true
		docker compose logs --no-color --tail 40 api || true
		echo
		echo "To go back to the version that was running before (run these in $PWD):"
		# The tag is the image's version label (2026-12-26-a9517df). Images from before the tags
		# were dated have no such label, and are tagged with their full commit SHA.
		old_tag=$(label "$old_image" org.opencontainers.image.version)
		case $old_tag in
		[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]-*) ;;
		*) old_tag=$old_revision ;;
		esac
		if [ -n "$old_tag" ]; then
			echo "  1. In .env, set IMAGE_TAG=$old_tag"
		else
			echo "  1. In .env, set IMAGE_TAG to the tag of the previous version (listed on the package page in GitHub Container Registry)"
		fi
		if [ -n "$backup" ]; then
			echo "  2. If the new version may have changed the database (a migration), put the backup back:"
			echo "       docker compose stop"
			echo "       docker compose run --rm --no-deps -T api sh -c 'cat > /data/db.sqlite3 && rm -f /data/db.sqlite3-wal /data/db.sqlite3-shm' < $backup"
		fi
		echo "  3. docker compose up -d --wait"
		echo "While IMAGE_TAG names a version, update.sh leaves that version in place; set it back to latest once main is fixed."
	} >&2
}
if ! up_output=$(docker compose up --detach --remove-orphans --wait --wait-timeout "$WAIT_TIMEOUT" 2>&1); then
	printf '%s\n' "$up_output" | sed 's/^/    /' >&2
	log "ERROR: the new containers did not start and become healthy (waited up to ${WAIT_TIMEOUT}s)." >&2
	rollback_help
	exit 1
fi

# End to end, the way a browser goes: through nginx in web to Django in api.
if ! docker compose exec -T web wget -q -O /dev/null http://127.0.0.1/api/auth/session; then
	log "ERROR: the containers are up, but the app does not answer through the web container." >&2
	rollback_help
	exit 1
fi
log "Updated; the app is answering."

# The images the old containers ran on are now unused; drop them (any version can be pulled again by its SHA tag).
docker image prune --force | sed -n '/: 0B$/d; s/^Total reclaimed space: */    Removed unused images, freeing /p'
