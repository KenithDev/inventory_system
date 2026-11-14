#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────
# Programa backup_diario.sh en el cron del usuario, todos los días a las
# 08:00 UTC (03:00 en Lima), y saca un primer backup para comprobar que
# funciona. Se puede ejecutar varias veces: no duplica la tarea.
#
# Uso, desde deploy/:  ./configurar_backups.sh
# ─────────────────────────────────────────────────────────────
set -euo pipefail
cd "$(dirname "$0")"

DIR="$(pwd)"
mkdir -p "$HOME/backups"
LINEA="0 8 * * * $DIR/backup_diario.sh >> $HOME/backups/backup.log 2>&1"

( crontab -l 2>/dev/null | grep -v 'backup_diario.sh' || true; echo "$LINEA" ) | crontab -

echo "→ Tarea programada:"
crontab -l | grep backup_diario.sh

echo "→ Primer backup de prueba:"
./backup_diario.sh
