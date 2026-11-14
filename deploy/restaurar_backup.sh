#!/usr/bin/env sh
# ─────────────────────────────────────────────────────────────
# Restaura un backup .sql (pg_dump en texto plano) en la base del compose de
# producción, copiando SOLO el esquema public.
#
# Los backups sacados de Supabase traen también auth, realtime, graphql,
# storage, etc., que un PostgreSQL normal no puede recrear. Por eso se cargan
# primero en una base temporal (los errores de esos esquemas se ignoran) y de
# ahí se copia únicamente public a la base real.
#
# Uso, desde deploy/ y con el compose ya levantado:
#   ./restaurar_backup.sh ~/backup.sql
#
# OJO: reemplaza el contenido actual del esquema public.
# ─────────────────────────────────────────────────────────────
set -eu

BACKUP="${1:?Uso: ./restaurar_backup.sh ruta/al/backup.sql}"
[ -f "$BACKUP" ] || { echo "No existe $BACKUP"; exit 1; }
# Ruta absoluta antes de movernos a deploy/, para poder lanzarlo desde cualquier sitio.
BACKUP="$(cd "$(dirname "$BACKUP")" && pwd)/$(basename "$BACKUP")"
cd "$(dirname "$0")"

COMPOSE="docker compose -f docker-compose.prod.yml --env-file prod.env"
. ./prod.env

psql_db() { $COMPOSE exec -T db psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" "$@"; }

echo "→ Deteniendo la API para que no escriba durante la restauración"
$COMPOSE stop api

echo "→ Cargando el backup en una base temporal (los errores de esquemas de Supabase son esperables)"
psql_db -d postgres -c "DROP DATABASE IF EXISTS tmp_restore" -c "CREATE DATABASE tmp_restore"
case "$BACKUP" in
  *.gz) LEER="gunzip -c" ;;   # los que saca backup_diario.sh
  *)    LEER="cat" ;;
esac
$LEER "$BACKUP" | $COMPOSE exec -T db psql -q -U "$POSTGRES_USER" -d tmp_restore > /dev/null 2>restaurar_errores.log || true
echo "  (errores guardados en restaurar_errores.log)"

echo "→ Reemplazando el esquema public de $POSTGRES_DB"
# Según la versión, pg_dump -n public emite o no CREATE SCHEMA public. Se
# recrea a mano y el sed vuelve idempotente el CREATE si viene en el volcado.
psql_db -d "$POSTGRES_DB" -c "DROP SCHEMA IF EXISTS public CASCADE" -c "CREATE SCHEMA public"
$COMPOSE exec -T db sh -c \
  "pg_dump -U '$POSTGRES_USER' -n public --no-owner --no-privileges tmp_restore \
   | sed 's/^CREATE SCHEMA public;/CREATE SCHEMA IF NOT EXISTS public;/' \
   | psql -v ON_ERROR_STOP=1 -q -U '$POSTGRES_USER' -d '$POSTGRES_DB'"

psql_db -d postgres -c "DROP DATABASE tmp_restore"

echo "→ Tablas restauradas:"
psql_db -d "$POSTGRES_DB" -tAc "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public'"
psql_db -d "$POSTGRES_DB" -tAc "SELECT 'usuarios: ' || count(*) FROM usuarios"

echo "→ Levantando la API (aplica migraciones pendientes al arrancar)"
$COMPOSE start api
echo "Listo."
