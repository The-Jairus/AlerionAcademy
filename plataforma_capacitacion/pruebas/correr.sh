#!/bin/bash
# Batería de pruebas de la plataforma.
#
#   ./pruebas/correr.sh            # todas
#   ./pruebas/correr.sh fechas     # una sola
#
# Siembra la base ANTES DE CADA prueba. No es exceso de celo: varias desactivan
# usuarios, reinician cursos o consumen asignaciones, así que corridas seguidas
# sobre la misma base se estorban entre sí y aparecen fallas que no existen.
#
# OJO: esto BORRA la base de datos. Nunca correrlo contra producción.
cd "$(dirname "$0")/.." || exit 1
TODAS="humo fechas historial revision vencidos cumple correo curso estreno"
malas=0
for t in ${1:-$TODAS}; do
  echo "BORRAR" | python3 reiniciar.py --todo >/dev/null 2>&1
  python3 seed.py >/dev/null 2>&1
  salida=$(python3 "pruebas/$t.py" 2>&1)
  n=$(echo "$salida" | grep -c "^  FALLA")
  if [ "$n" -gt 0 ]; then
    echo "### $t ($n)"; echo "$salida" | grep "^  FALLA" | head -10; malas=$((malas+1))
  else
    echo "ok  $t"
  fi
done
echo "---"
if [ "$malas" -eq 0 ]; then echo "TODO EN VERDE"; else echo "$malas prueba(s) con fallas"; exit 1; fi
