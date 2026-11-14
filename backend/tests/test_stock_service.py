"""Pruebas de app/services/stock.py — el semáforo de existencias (RF04).

Movidas desde tests/test_movimientos.py cuando `calcular_estado` se extrajo
del router app/api/v1/stock.py a este servicio: es una función pura, sin
`db: Session`, así que no necesita ninguna de las fixtures de base de datos
que sí usa el resto de tests de ese archivo.
"""
from decimal import Decimal

import pytest

from app.services.stock import calcular_estado


@pytest.mark.parametrize(
    ("cantidad", "minimo", "esperado"),
    [
        ("99", "100", "CRITICO"),    # por debajo del mínimo
        ("0", "100", "CRITICO"),     # sin existencia
        ("100", "100", "BAJO"),      # justo en el mínimo: aún no es holgura
        ("119", "100", "BAJO"),      # dentro del margen del 20 %
        ("120", "100", "NORMAL"),    # límite superior del margen
        ("500", "100", "NORMAL"),
        ("0", "0", "NORMAL"),        # sin control de existencias: nunca alarma
    ],
)
def test_calcular_estado(cantidad, minimo, esperado):
    assert calcular_estado(Decimal(cantidad), Decimal(minimo)) == esperado
