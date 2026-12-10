#!/bin/sh
# Copyright 2024, Reef Technologies (reef.pl), All rights reserved.
set -eux

# Run one deployment at a time: the release follower and manual runs share this checkout and the
# Compose project. bin/follow-release.sh locks this directory before checking out and passes the
# lock on file descriptor 9; a manual run takes the lock here.
if [ -z "${DEPLOY_LOCK_HELD:-}" ]; then
    exec 9<.
fi
if ! flock -n 9; then
    echo "Another deployment is running. Run ./deploy.sh again after it finishes." >&2
    exit 1
fi

if [ ! -f ".env" ]; then
    echo "\e[31mPlease setup the environment first!\e[0m";
    exit 1;
fi

# nginx does not start without its certificates. Check them before anything is stopped, so a
# missing file fails the deployment here instead of after the migrations.
NGINX_HOST="$(sed -n 's/^NGINX_HOST=//p' .env | tail -n 1 | tr -d '\r"'"'"'')"
: "${NGINX_HOST:?NGINX_HOST is empty in .env}"
for f in letsencrypt/etc/dhparams/dhparam.pem \
    "letsencrypt/etc/live/$NGINX_HOST/fullchain.pem" \
    "letsencrypt/etc/live/$NGINX_HOST/privkey.pem" \
    "letsencrypt/etc/live/$NGINX_HOST/chain.pem" \
    nginx/monitoring_certs/cert.crt \
    nginx/monitoring_certs/cert.key \
    nginx/monitoring_certs/ca.crt; do
    if [ ! -f "$f" ]; then
        echo "Missing $f, which nginx needs; see the first deployment steps in README.md" >&2
        exit 1
    fi
done
NGINX_BASIC_AUTH="$(sed -n 's/^NGINX_BASIC_AUTH=//p' .env | tail -n 1 | tr -d '\r"'"'"'')"
if [ -n "$NGINX_BASIC_AUTH" ] && [ "$NGINX_BASIC_AUTH" != off ] && [ ! -f nginx/basic_auth/htpasswd ]; then
    echo "Missing nginx/basic_auth/htpasswd, which NGINX_BASIC_AUTH needs; see \"Basic authentication\" in README.md" >&2
    exit 1
fi

# The application image is the one published for the deployed commit; bin/follow-release.sh pins its digest.
if [ ! -f docker-compose.override.yml ]; then
    echo "Missing docker-compose.override.yml, which bin/follow-release.sh writes; see README.md" >&2
    exit 1
fi

docker compose build --pull
docker compose pull --ignore-buildable

# start db in case it hasn't been launched before, and wait until it accepts connections
docker compose up -d --wait db
# backup db before any database changes
docker compose run --rm backups ./backup-db.sh

# collect static files to external storage while old app is still running
# docker compose run --rm app sh -c "python manage.py collectstatic --no-input"

# Stop app/celery services before migrations to avoid schema mismatches
SERVICES=$(docker compose ps --services 2>/dev/null | grep -E '^(app|celery-worker|celery-beat)$' || true)
if [ -n "$SERVICES" ]; then
    # shellcheck disable=2086
    docker compose stop $SERVICES
fi
# start the app container only in order to perform migrations; stop if the database is not ready
docker compose run --rm app sh -c "python manage.py wait_for_database --timeout 10 && python manage.py migrate"
docker compose run --rm app sh prometheus-cleanup.sh

# start everything and wait until each service is running and its health check passes;
# drop containers of services removed from docker-compose.yml
docker compose up -d --remove-orphans --wait --wait-timeout 300

# nginx resolves upstream container names once at config load; containers
# recreated above (e.g. postgres-exporter) get new IPs, so re-resolve
docker compose exec nginx nginx -s reload || true

# the deployment succeeds only when the app answers over HTTPS through nginx
docker compose exec -T nginx sh -c 'curl -fsSk --retry 5 --retry-delay 2 --retry-all-errors \
    --resolve "$NGINX_HOST:443:127.0.0.1" "https://$NGINX_HOST/alive/" -o /dev/null'

# Clean expired sessions after migrations and startup to avoid extending downtime.
echo "Clearing expired Django sessions"
docker compose exec -T -e PROMETHEUS_EXPORT_MIGRATIONS=0 app python manage.py clearsessions \
    || echo "Warning: expired Django session cleanup failed" >&2

# Reclaim disk space; a failed cleanup never fails the deploy. Builds keep
# reusing the cache they need, so anything unused for 3 days is stale.
PRUNE_UNTIL="until=72h"
# build cache: layers no build has used for 3 days (old dependency and frontend layers)
docker builder prune -f --filter "$PRUNE_UNTIL" || true
# images no container uses, created over 3 days ago: earlier app builds, one-off pulls
docker image prune -af --filter "$PRUNE_UNTIL" || true
