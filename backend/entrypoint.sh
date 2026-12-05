#!/bin/sh
set -e
# A host folder mounted at /data must be writable by this user, or SQLite fails obscurely later.
if ! touch "${DATA_DIR:-/data}/.write-test" 2>/dev/null; then
    echo "The data folder (${DATA_DIR:-/data}) is not writable by user $(id -u):$(id -g)." >&2
    echo "On the host, run: chown -R $(id -u):$(id -g) <the folder set as DATA_DIR>" >&2
    exit 1
fi
rm -f "${DATA_DIR:-/data}/.write-test"
python manage.py migrate --noinput
python manage.py seed_label_templates
python manage.py rebuild_search_index
python manage.py collectstatic --noinput --clear -v 0
exec gunicorn config.wsgi --bind 0.0.0.0:8000 --workers 3 --access-logfile -
