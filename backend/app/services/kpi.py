"""Indicadores semanales — EI (RF12), RM (RF13) y NCD (RF14)."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.semanas import SemanaISO, semana_iso_de, semanas_iso_en_rango
from app.models import (
    Conteo,
    ConteoDetalle,
    Despacho,
    DocumentoVenta,
    IndicadorSemanal,
    MovimientoInventario,
    PedidoDetalle,
    Producto,
    TipoMovimiento,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ResultadoEI:
    anio: int
    semana_iso: int
    fecha_inicio_semana: date
    ei: Decimal | None
    n_conteos: int


def calcular_ei_semana(db: Session, anio: int, semana_iso: int) -> ResultadoEI:
    """Proporción de diferencia valorizada sobre valor en sistema (0 = exacto)."""
    semana = SemanaISO(anio, semana_iso)
    zona = ZoneInfo(settings.tz)
    inicio = datetime.combine(semana.fecha_inicio, datetime.min.time(), tzinfo=zona)
    fin_exclusivo = datetime.combine(semana.fecha_fin_exclusiva, datetime.min.time(), tzinfo=zona)

    ids_conteos = db.scalars(
        select(Conteo.id)
        .join(ConteoDetalle, ConteoDetalle.conteo_id == Conteo.id)
        .where(
            Conteo.estado == "CERRADO",
            Conteo.cerrado_en >= inicio,
            Conteo.cerrado_en < fin_exclusivo,
        )
        .group_by(Conteo.id)
        .having(
            func.count(func.distinct(ConteoDetalle.producto_id))
            >= settings.ei_min_productos_conteo
        )
    ).all()

    if not ids_conteos:
        return ResultadoEI(anio, semana_iso, semana.fecha_inicio, ei=None, n_conteos=0)

    # El indicador se mide en SOLES, no en cajas: así una diferencia de un
    # producto caro pesa más que la de uno barato, que es el sentido de
    # «valor de la diferencia sobre valor total del inventario».
    precio_caja = func.coalesce(Producto.precio_por_caja, 0)
    precio_unidad = func.coalesce(Producto.precio_por_unidad, 0)

    valor_diferencia = (
        func.abs(ConteoDetalle.diferencia) * precio_caja
        + func.abs(ConteoDetalle.diferencia_unidades) * precio_unidad
    )
    valor_sistema = (
        ConteoDetalle.cantidad_sistema * precio_caja
        + ConteoDetalle.unidades_sistema * precio_unidad
    )

    suma_abs_diferencia, suma_sistema = db.execute(
        select(func.sum(valor_diferencia), func.sum(valor_sistema))
        .select_from(ConteoDetalle)
        .join(Producto, Producto.id == ConteoDetalle.producto_id)
        .where(ConteoDetalle.conteo_id.in_(ids_conteos))
    ).one()

    if not suma_sistema:
        return ResultadoEI(
            anio, semana_iso, semana.fecha_inicio, ei=None, n_conteos=len(ids_conteos)
        )

    ei = suma_abs_diferencia / suma_sistema
    return ResultadoEI(anio, semana_iso, semana.fecha_inicio, ei=ei, n_conteos=len(ids_conteos))


@dataclass(frozen=True, slots=True)
class ResultadoNCD:
    anio: int
    semana_iso: int
    fecha_inicio_semana: date
    ncd: Decimal | None
    n_despachos: int
    n_lineas: int


def calcular_ncd_semana(db: Session, anio: int, semana_iso: int) -> ResultadoNCD:
    """Proporción de líneas de pedido despachadas dentro del plazo."""
    semana = SemanaISO(anio, semana_iso)
    zona = ZoneInfo(settings.tz)
    inicio = datetime.combine(semana.fecha_inicio, datetime.min.time(), tzinfo=zona)
    fin_exclusivo = datetime.combine(semana.fecha_fin_exclusiva, datetime.min.time(), tzinfo=zona)

    n_despachos, n_lineas, a_tiempo = db.execute(
        select(
            func.count(func.distinct(Despacho.id)),
            func.count(PedidoDetalle.id),
            func.sum(case((Despacho.cumplio_plazo.is_(True), 1), else_=0)),
        )
        .select_from(Despacho)
        .join(PedidoDetalle, PedidoDetalle.pedido_id == Despacho.pedido_id)
        .where(
            Despacho.fecha_real >= inicio,
            Despacho.fecha_real < fin_exclusivo,
        )
    ).one()

    if not n_lineas:
        return ResultadoNCD(
            anio, semana_iso, semana.fecha_inicio, ncd=None, n_despachos=0, n_lineas=0
        )

    ncd = Decimal(a_tiempo) / Decimal(n_lineas)
    return ResultadoNCD(
        anio, semana_iso, semana.fecha_inicio,
        ncd=ncd, n_despachos=n_despachos, n_lineas=n_lineas,
    )


def _stock_a_fecha(db: Session, fecha_corte: datetime) -> Decimal:
    """Valor del inventario, en SOLES, justo antes de `fecha_corte`.

    Se reconstruye desde el kardex sumando entradas y restando salidas, y se
    valoriza a precio de venta. Las unidades sueltas se cuentan con su propio
    precio: son la misma mercadería, pero no valen lo mismo por lata.
    """
    signo = case((TipoMovimiento.naturaleza == "+", 1), else_=-1)
    valor = signo * (
        MovimientoInventario.cantidad * func.coalesce(Producto.precio_por_caja, 0)
        + MovimientoInventario.unidades * func.coalesce(Producto.precio_por_unidad, 0)
    )
    total = db.scalar(
        select(func.sum(valor))
        .select_from(MovimientoInventario)
        .join(TipoMovimiento, MovimientoInventario.tipo_movimiento_id == TipoMovimiento.id)
        .join(Producto, Producto.id == MovimientoInventario.producto_id)
        .where(MovimientoInventario.fecha_movimiento < fecha_corte)
    )
    return total or Decimal("0")


@dataclass(frozen=True, slots=True)
class ResultadoRM:
    anio: int
    semana_iso: int
    fecha_inicio_semana: date
    rm: Decimal | None
    dias_cobertura: Decimal | None
    ventas_del_periodo: Decimal
    inventario_promedio: Decimal


def calcular_rm_semana(db: Session, anio: int, semana_iso: int) -> ResultadoRM:
    """Rotación de mercancías: ventas sin IGV de la semana / inventario promedio."""
    semana = SemanaISO(anio, semana_iso)
    zona = ZoneInfo(settings.tz)
    inicio = datetime.combine(semana.fecha_inicio, datetime.min.time(), tzinfo=zona)
    fin_exclusivo = datetime.combine(semana.fecha_fin_exclusiva, datetime.min.time(), tzinfo=zona)

    ventas_del_periodo = db.scalar(
        select(func.sum(DocumentoVenta.subtotal)).where(
            DocumentoVenta.anulado_en.is_(None),
            DocumentoVenta.fecha_emision >= semana.fecha_inicio,
            DocumentoVenta.fecha_emision < semana.fecha_fin_exclusiva,
        )
    ) or Decimal("0")

    stock_inicio = _stock_a_fecha(db, inicio)
    stock_fin = _stock_a_fecha(db, fin_exclusivo)
    inventario_promedio = (stock_inicio + stock_fin) / 2

    if inventario_promedio == 0:
        return ResultadoRM(
            anio, semana_iso, semana.fecha_inicio,
            rm=None, dias_cobertura=None,
            ventas_del_periodo=ventas_del_periodo, inventario_promedio=inventario_promedio,
        )

    rm = ventas_del_periodo / inventario_promedio
    dias_cobertura = (Decimal("7") / rm) if rm != 0 else None
    return ResultadoRM(
        anio, semana_iso, semana.fecha_inicio,
        rm=rm, dias_cobertura=dias_cobertura,
        ventas_del_periodo=ventas_del_periodo, inventario_promedio=inventario_promedio,
    )


def determinar_fase(fecha_inicio_semana: date) -> str:
    """PREPRUEBA/POSPRUEBA según `settings.fase_corte_posprueba`."""
    corte = settings.fase_corte_posprueba
    if corte is None:
        logger.warning(
            "FASE_CORTE_POSPRUEBA no está configurada; marcando la semana %s como "
            "POSPRUEBA por defecto.",
            fecha_inicio_semana,
        )
        return "POSPRUEBA"
    return "PREPRUEBA" if fecha_inicio_semana < corte else "POSPRUEBA"


def calcular_y_guardar_semana(db: Session, anio: int, semana_iso: int) -> IndicadorSemanal:
    """Calcula EI, RM y NCD de una semana y hace upsert de su fila."""
    resultado_ei = calcular_ei_semana(db, anio, semana_iso)
    resultado_ncd = calcular_ncd_semana(db, anio, semana_iso)
    resultado_rm = calcular_rm_semana(db, anio, semana_iso)
    fase = determinar_fase(resultado_ei.fecha_inicio_semana)

    fila = db.scalar(
        select(IndicadorSemanal).where(
            IndicadorSemanal.anio == anio, IndicadorSemanal.semana_iso == semana_iso
        )
    )
    if fila is None:
        fila = IndicadorSemanal(anio=anio, semana_iso=semana_iso)
        db.add(fila)

    fila.fecha_inicio_semana = resultado_ei.fecha_inicio_semana
    fila.ei = resultado_ei.ei
    fila.ncd = resultado_ncd.ncd
    fila.rm = resultado_rm.rm
    fila.dias_cobertura = resultado_rm.dias_cobertura
    fila.fase = fase
    db.flush()
    return fila


def calcular_y_guardar_semana_actual(db: Session, hoy: date | None = None) -> IndicadorSemanal:
    fecha = hoy or datetime.now(ZoneInfo(settings.tz)).date()
    semana = semana_iso_de(fecha)
    return calcular_y_guardar_semana(db, semana.anio, semana.semana)


def calcular_y_guardar_rango(db: Session, desde: date, hasta: date) -> list[IndicadorSemanal]:
    return [
        calcular_y_guardar_semana(db, semana.anio, semana.semana)
        for semana in semanas_iso_en_rango(desde, hasta)
    ]
