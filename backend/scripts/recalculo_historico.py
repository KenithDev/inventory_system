"""Recalcula el histórico semanal; solo inserta las filas si se pasa --guardar."""
from __future__ import annotations

import argparse
import sys
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import settings  # noqa: E402
from app.core.database import SessionLocal  # noqa: E402
from app.ml import recalculo_historico  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--desde", type=date.fromisoformat, help="AAAA-MM-DD; por defecto, el primer movimiento"
    )
    parser.add_argument("--hasta", type=date.fromisoformat, help="AAAA-MM-DD; por defecto, hoy")
    parser.add_argument("--guardar", action="store_true", help="Inserta las filas calculadas")
    args = parser.parse_args()

    hasta = args.hasta or datetime.now(ZoneInfo(settings.tz)).date()
    db = SessionLocal()
    try:
        desde = args.desde or recalculo_historico.primera_fecha(db)
        filas = recalculo_historico.ejecutar(db, desde, hasta) if desde else []
        for fila in filas:
            marca = "NUEVA" if fila.es_nueva else "sigue"
            print(
                f"{fila.fecha_corte}  prod={fila.producto_id:<4} {marca}  "
                f"stock={fila.stock_actual_momento}  rop={fila.punto_reorden_momento}  "
                f"sugerido={fila.cantidad_sugerida}  lista={fila.fecha_propuesta}  "
                f"{fila.algoritmo} mase={fila.mase} semanas={fila.semanas_entrenamiento}"
            )
        print(f"{len(filas)} filas, {sum(f.es_nueva for f in filas)} nuevas.")
        if args.guardar:
            insertadas, omitidas = recalculo_historico.guardar(db, filas)
            db.commit()
            print(f"{insertadas} insertadas, {omitidas} omitidas.")
    finally:
        db.close()


if __name__ == "__main__":
    main()
