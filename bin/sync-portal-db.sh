#! /bin/bash
set -e
set -o pipefail

export DATABASE_HOST="op://WMA_Developers/CEP DEV Database Credentials/DATABASE_HOST"
export PORTAL_DB_PASSWORD="op://WMA_Developers/CEP DEV Database Credentials/PORTAL_DB_PASSWORD"
export PORTAL_DB_NAME="op://WMA_Developers/CEP DEV Database Credentials/PORTAL_DB_NAME"
export PORTAL_DB_USER="op://WMA_Developers/CEP DEV Database Credentials/PORTAL_DB_USER"

echo "Stopping containers and removing Postgres volume..."
docker volume rm docker_core_portal_postgres_data
docker compose -f ./server/conf/docker/docker-compose-dev.all.debug.yml up -d postgres

echo "syncing database from dev.cep..."
op run -- \
docker run -e DATABASE_HOST -e PORTAL_DB_NAME -e PORTAL_DB_USER -e PORTAL_DB_PASSWORD --init --rm -i \
postgres:16.16 /bin/bash -s <<'EOF'
    set -o pipefail
    pg_dump --verbose -Fc postgresql://${PORTAL_DB_USER}:${PORTAL_DB_PASSWORD}@${DATABASE_HOST}:5432/${PORTAL_DB_NAME} | \
    pg_restore --verbose --no-owner --role=dev -d postgres://dev:dev@host.docker.internal:5432/dev
EOF

echo "Sync complete, cleaning up..."
docker compose -f ./server/conf/docker/docker-compose-dev.all.debug.yml down
