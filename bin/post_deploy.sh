#!/bin/sh
# Stop at the first failing command, so a failed migration fails the deployment
set -e

# Execute structure migrations
python manage.py migrate

# Report pages whose sitemap <lastmod> changed to IndexNow (pages/indexnow.py).
# Does nothing without INDEXNOW_KEY and never fails the deployment.
python manage.py indexnow_ping || true
