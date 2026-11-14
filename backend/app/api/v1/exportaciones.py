"""Exportación de los datos de cada indicador — EI (RF12), RM (RF13), NCD (RF14)."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import administrador_o_almacen, administrador_o_gerencia, solo_administrador
from app.services import exportaciones as servicio

router = APIRouter(prefix="/exportaciones", tags=["Exportaciones"])


class _Semana(BaseModel):
    semana: str
    fecha_inicio: date
    fecha_fin: date


class InventarioProducto(BaseModel):
    """Stock de un producto al abrir (`inicio`) o cerrar (`fin`) la semana."""

    semana: str
    momento: str
    codigo_sku: str
    producto: str
    cajas: Decimal
    unidades: int
    precio_por_caja: Decimal | None
    precio_por_unidad: Decimal | None


# ── EI ──
class SemanaEI(_Semana):
    conteos_cerrados: int
    valor_diferencia_cajas_soles: Decimal
    valor_diferencia_unidades_soles: Decimal
    valor_diferencia_soles: Decimal
    valor_sistema_contado_soles: Decimal
    ei: Decimal | None
    inventario_inicio_soles: Decimal
    inventario_fin_soles: Decimal


class DetalleConteo(BaseModel):
    semana: str
    fecha_cierre: datetime
    conteo_id: int
    almacen: str
    ubicacion: str
    codigo_sku: str
    producto: str
    cajas_sistema: Decimal
    cajas_fisicas: Decimal
    diferencia_cajas: Decimal
    unidades_sistema: int
    unidades_fisicas: int
    diferencia_unidades: int
    precio_por_caja: Decimal | None
    precio_por_unidad: Decimal | None
    valor_diferencia_cajas_soles: Decimal
    valor_diferencia_unidades_soles: Decimal
    valor_diferencia_soles: Decimal
    valor_sistema_soles: Decimal
    incluido_en_ei: bool


class ExportacionConteos(BaseModel):
    semanal: list[SemanaEI]
    detalle: list[DetalleConteo]
    inventario: list[InventarioProducto]


# ── NCD ──
class SemanaNCD(_Semana):
    lineas_a_tiempo: int
    lineas: int


class DetalleDespacho(BaseModel):
    semana: str
    fecha_despacho: datetime
    pedido_id: int
    cliente: str
    codigo_sku: str
    producto: str
    cajas: Decimal
    fecha_limite: date
    cumplio_plazo: bool


class ExportacionDespachos(BaseModel):
    semanal: list[SemanaNCD]
    detalle: list[DetalleDespacho]


# ── RM ──
class SemanaRM(_Semana):
    comprobantes: int
    ventas_soles: Decimal
    inventario_inicio_soles: Decimal
    inventario_fin_soles: Decimal
    rm: Decimal | None


class DetalleVenta(BaseModel):
    semana: str
    fecha_emision: date
    tipo_documento: str
    serie: str
    numero: str
    cliente: str
    subtotal: Decimal


class ExportacionVentas(BaseModel):
    semanal: list[SemanaRM]
    detalle: list[DetalleVenta]
    inventario: list[InventarioProducto]


def _validar_rango(desde: date | None, hasta: date | None) -> None:
    if desde and hasta and hasta < desde:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="La fecha final no puede ser anterior a la inicial.",
        )


@router.get("/conteos", response_model=ExportacionConteos, summary="Datos de conteos (EI)")
def exportar_conteos(
    desde: date | None = Query(None),
    hasta: date | None = Query(None),
    db: Session = Depends(get_db),
    _=Depends(administrador_o_almacen),
) -> dict:
    """Por semana: valor de la diferencia (S/) y valor del inventario."""
    _validar_rango(desde, hasta)
    return servicio.exportar_conteos(db, desde, hasta)


@router.get(
    "/despachos", response_model=ExportacionDespachos, summary="Datos de despachos (NCD)",
)
def exportar_despachos(
    desde: date | None = Query(None),
    hasta: date | None = Query(None),
    db: Session = Depends(get_db),
    _=Depends(solo_administrador),
) -> dict:
    """Por semana: líneas de pedido despachadas a tiempo y totales."""
    _validar_rango(desde, hasta)
    return servicio.exportar_despachos(db, desde, hasta)


@router.get("/ventas", response_model=ExportacionVentas, summary="Datos de ventas (RM)")
def exportar_ventas(
    desde: date | None = Query(None),
    hasta: date | None = Query(None),
    db: Session = Depends(get_db),
    _=Depends(administrador_o_gerencia),
) -> dict:
    """Por semana: ventas sin IGV (S/) e inventario al abrir y cerrar."""
    _validar_rango(desde, hasta)
    return servicio.exportar_ventas(db, desde, hasta)
