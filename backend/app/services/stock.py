"""Regla de negocio del semáforo de existencias.  RF04."""
from __future__ import annotations

from decimal import Decimal

FACTOR_AVISO = Decimal("1.20")

ESTADO_CRITICO = "CRITICO"
ESTADO_BAJO = "BAJO"
ESTADO_NORMAL = "NORMAL"


def calcular_estado(cantidad: Decimal, minimo: Decimal) -> str:
    """Semáforo de la existencia."""
    if minimo <= 0:
        return ESTADO_NORMAL
    if cantidad < minimo:
        return ESTADO_CRITICO
    if cantidad < minimo * FACTOR_AVISO:
        return ESTADO_BAJO
    return ESTADO_NORMAL
