#!/usr/bin/env bash
# Recordatorio de capacitación vencida, para correrlo A MANO.
#
#   cd /root/AlerionAcademy/plataforma_capacitacion
#   ./despliegue/recordatorios.sh
#
# YA NO HAY QUE INSTALAR NADA EN EL CRON DEL SERVIDOR. De eso se encarga el
# servicio `recordatorios` de docker-compose, que sube con el resto del stack
# y se levanta solo si el servidor se reinicia. Este script queda para empujar
# una corrida fuera de hora, por ejemplo al terminar una migración.
#
# Si quedaron líneas viejas en el crontab, quítalas: no hacen daño —nadie
# recibe dos correos— pero levantan dos procesos sobre la misma base.
#   crontab -l | grep -v recordatorios.sh | crontab -
#
# El script no envía nada dos veces el mismo día aunque se dispare de más.
set -euo pipefail

APP_DIR="${APP_DIR:-/root/AlerionAcademy/plataforma_capacitacion}"
cd "$APP_DIR"

echo "===== $(date -u '+%Y-%m-%d %H:%M:%S UTC') ====="

# Si el contenedor no está arriba, no es un error del recordatorio: se avisa y ya.
if ! docker compose ps --status running --quiet app | grep -q .; then
    echo "El contenedor 'app' no está corriendo. No se envía ningún recordatorio."
    exit 0
fi

docker compose exec -T app python recordatorios.py
