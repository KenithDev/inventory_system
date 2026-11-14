"""Cálculo manual de indicadores semanales — RF12-14."""
from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.database import SessionLocal  # noqa: E402
from app.models import IndicadorSemanal  # noqa: E402
from app.services.kpi import (  # noqa: E402
    calcular_y_guardar_rango,
    calcular_y_guardar_semana_actual,
)


def imprimir(fila: IndicadorSemanal) -> None:
    ei = f"{fila.ei:.4f}" if fila.ei is not None else "—"
    ncd = f"{fila.ncd:.4f}" if fila.ncd is not None else "—"
    rm = f"{fila.rm:.4f}" if fila.rm is not None else "—"
    cobertura = f"{fila.dias_cobertura:.2f}d" if fila.dias_cobertura is not None else "—"
    print(
        f"{fila.anio}-W{fila.semana_iso:02d}  EI={ei}  NCD={ncd}  RM={rm}  "
        f"Cobertura={cobertura}  fase={fila.fase}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--desde", type=date.fromisoformat, help="AAAA-MM-DD")
    parser.add_argument("--hasta", type=date.fromisoformat, help="AAAA-MM-DD")
    args = parser.parse_args()

    if bool(args.desde) != bool(args.hasta):
        parser.error("--desde y --hasta se usan juntos.")

    db = SessionLocal()
    try:
        if args.desde and args.hasta:
            filas = calcular_y_guardar_rango(db, args.desde, args.hasta)
        else:
            filas = [calcular_y_guardar_semana_actual(db)]
        db.commit()
        for fila in filas:
            imprimir(fila)
    finally:
        db.close()


if __name__ == "__main__":
    main()
