#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────
# Saca un backup comprimido del esquema public y borra los de más de
# RETENCION_DIAS días. Lo ejecuta cron todos los días (ver
# configurar_backups.sh); también se puede lanzar a mano.
#
# Los archivos quedan en ~/backups/inventario-AAAA-MM-DD_HHMM.sql.gz y se
# restauran con:  ./restaurar_backup.sh ~/backups/<archivo>.sql.gz
# ─────────────────────────────────────────────────────────────
set -euo pipefail
cd "$(dirname "$0")"

DESTINO="${DESTINO:-$HOME/backups}"
RETENCION_DIAS="${RETENCION_DIAS:-14}"
COMPOSE="docker compose -f docker-compose.prod.yml --env-file prod.env"
. ./prod.env

mkdir -p "$DESTINO"
archivo="$DESTINO/inventario-$(date +%F_%H%M).sql.gz"
temporal="$archivo.parcial"
# Si algo falla a medias, no deja el .parcial tirado.
trap 'rm -f "$temporal"' EXIT

$COMPOSE exec -T db pg_dump -U "$POSTGRES_USER" -n public --no-owner --no-privileges "$POSTGRES_DB" \
  | gzip > "$temporal"

# Un volcado sin la tabla de usuarios significa que algo salió mal: no se
# guarda para no dejar un backup roto con apariencia de bueno.
# grep -c y no -q: -q corta la lectura antes de tiempo, gunzip recibe SIGPIPE
# y con pipefail un backup bueno se daría por fallido.
if ! gunzip -c "$temporal" | grep -c '^COPY public.usuarios' > /dev/null; then
  rm -f "$temporal"
  echo "$(date '+%F %T') ERROR: el volcado salió incompleto" >&2
  exit 1
fi
mv "$temporal" "$archivo"

find "$DESTINO" -name 'inventario-*.sql.gz' -mtime +"$RETENCION_DIAS" -delete

echo "$(date '+%F %T') OK $(du -h "$archivo" | cut -f1) $archivo"
