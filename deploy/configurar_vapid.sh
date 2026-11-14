#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────
# Genera las claves VAPID (notificaciones push) dentro del contenedor de la
# API, las guarda en prod.env y recrea la API para que las tome.
#
# Si prod.env ya tiene claves, no hace nada: regenerarlas invalidaría las
# suscripciones de todos los dispositivos.
#
# Uso, desde deploy/:  ./configurar_vapid.sh
# ─────────────────────────────────────────────────────────────
set -euo pipefail
cd "$(dirname "$0")"

COMPOSE="docker compose -f docker-compose.prod.yml --env-file prod.env"

if grep -qE '^VAPID_CLAVE_PUBLICA=.+' prod.env; then
  echo "prod.env ya tiene claves VAPID; no se tocan."
  exit 0
fi

echo "→ Generando claves VAPID"
salida="$($COMPOSE exec -T api python scripts/generar_claves_vapid.py)"
publica="$(sed -n 's/^VAPID_CLAVE_PUBLICA=//p' <<<"$salida")"
privada="$(sed -n 's/^VAPID_CLAVE_PRIVADA=//p' <<<"$salida")"
[ -n "$publica" ] && [ -n "$privada" ] || { echo "No se pudieron generar las claves"; exit 1; }

# Las claves son base64url ([A-Za-z0-9_-]), así que "|" es un separador seguro.
for var in VAPID_CLAVE_PUBLICA VAPID_CLAVE_PRIVADA; do
  grep -q "^$var=" prod.env || echo "$var=" >> prod.env
done
sed -i "s|^VAPID_CLAVE_PUBLICA=.*|VAPID_CLAVE_PUBLICA=$publica|; s|^VAPID_CLAVE_PRIVADA=.*|VAPID_CLAVE_PRIVADA=$privada|" prod.env

echo "→ Recreando la API con las claves nuevas"
$COMPOSE up -d --no-deps --force-recreate api

echo "Listo. Clave pública: $publica"
