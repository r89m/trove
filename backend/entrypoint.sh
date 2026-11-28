#!/bin/sh
set -e
python manage.py migrate --noinput
python manage.py seed_label_templates
python manage.py rebuild_search_index
python manage.py collectstatic --noinput --clear -v 0
exec gunicorn config.wsgi --bind 0.0.0.0:8000 --workers 3 --access-logfile -
