#!/bin/sh
# Railway pre-deploy command: sh bin/pre_deploy.sh
# Runs in a separate container before the new version goes live; a
# non-zero exit stops the deployment and the old version keeps running.
# Stop at the first failing command, so a failed migration (or a live
# Stripe key, system check billing.E001) fails the deployment.
set -e

# Execute structure migrations
python manage.py migrate

# Report pages whose sitemap <lastmod> changed to IndexNow (pages/indexnow.py).
# Does nothing without INDEXNOW_KEY and never fails the deployment.
python manage.py indexnow_ping || true
