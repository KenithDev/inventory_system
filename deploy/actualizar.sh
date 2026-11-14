#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────
# Publica la última versión de main de los dos repos: trae los cambios,
# reconstruye las imágenes y recrea la API y Caddy. La API aplica sola las
# migraciones al arrancar.
#
# Uso, desde deploy/:  ./actualizar.sh
# ─────────────────────────────────────────────────────────────
set -euo pipefail
cd "$(dirname "$0")"

echo "→ Backend";  git -C .. pull --ff-only
echo "→ Frontend"; git -C ../../inventory_system_frontend pull --ff-only

dc() { docker compose -f docker-compose.prod.yml --env-file prod.env "$@"; }

echo "→ Reconstruyendo y reiniciando"
dc build
# `up --build` no siempre recrea un contenedor cuya imagen cambió (Caddy se
# quedó con la imagen vieja con compose v5.7.1), así que la API y Caddy se
# recrean siempre. La base no se toca: solo se asegura que esté arriba y sana.
dc up -d --wait db
dc up -d --no-deps --force-recreate api caddy
docker image prune -f > /dev/null

dc ps
