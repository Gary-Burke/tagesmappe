#!/bin/sh
# Start command of the web service (Procfile "web": sh bin/start.sh).
# Railway's builder (Railpack) does not run collectstatic, and files the
# pre-deploy command writes are not kept, so the static files are
# collected here, at each container start. It takes a few seconds and
# CompressedManifestStaticFilesStorage needs its manifest to serve pages.
set -e

python manage.py collectstatic --noinput

# Railway sets PORT; 8000 is only a local fallback.
exec gunicorn tagesmappe.wsgi --bind "0.0.0.0:${PORT:-8000}" --log-file - \
    --access-logformat '%(h)s %(l)s %(u)s %(t)s "%(r)s" %(s)s %(b)s "%(f)s" "%(a)s" %(L)s'
