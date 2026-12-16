#! /bin/bash
set -e
set -o pipefail

export DATABASE_HOST="op://WMA_Developers/CEP DEV Database Credentials/DATABASE_HOST"
export CMS_DB_PASSWORD="op://WMA_Developers/CEP DEV Database Credentials/CMS_DB_PASSWORD"
export CMS_DB_NAME="op://WMA_Developers/CEP DEV Database Credentials/CMS_DB_NAME"
export CMS_DB_USER="op://WMA_Developers/CEP DEV Database Credentials/CMS_DB_USER"

echo "Stopping containers and removing Postgres volume..."
docker volume rm docker_core_cms_postgres_data
docker compose -f ./server/conf/docker/docker-compose-dev.all.debug.yml up -d postgrescms

echo "syncing database from dev.cep..."
op run -- \
docker run -e DATABASE_HOST -e CMS_DB_NAME -e CMS_DB_USER -e CMS_DB_PASSWORD --init --rm -i \
postgres:16.16 /bin/bash -s <<'EOF'
    set -o pipefail
    pg_dump --verbose -Fc postgresql://${CMS_DB_USER}:${CMS_DB_PASSWORD}@${DATABASE_HOST}:5432/${CMS_DB_NAME} | \
    pg_restore --verbose --no-owner --role=postgresadmin -d postgres://postgresadmin:taccforever@host.docker.internal:5433/taccsite
EOF

echo "Sync complete, cleaning up..."
docker compose -f ./server/conf/docker/docker-compose-dev.all.debug.yml down
