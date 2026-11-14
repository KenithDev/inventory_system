"""Datos para exportar a Excel — uno por indicador de la tesis (fichas post-test).

Cada exportación trae dos tablas:

- `semanal`: una fila por semana (lunes a domingo) con los dos insumos de la
  fórmula de la ficha, sin el indicador calculado. La fórmula la aplica quien
  analiza el Excel.
- `detalle`: las filas que suman a la tabla semanal, para poder verificarla.

Se usan los mismos criterios que el cálculo del sistema (`app.services.kpi`):
conteos CERRADOS por semana de cierre, ventas no anuladas y despachos por la
semana en que salieron.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.semanas import SemanaISO, semana_iso_de, semanas_iso_en_rango
from app.models import (
    Almacen,
    Cliente,
    Conteo,
    ConteoDetalle,
    Despacho,
    DocumentoVenta,
    MovimientoInventario,
    Pedido,
    PedidoDetalle,
    Producto,
    TipoMovimiento,
    Ubicacion,
)

CERO = Decimal("0")


def _zona() -> ZoneInfo:
    return ZoneInfo(settings.tz)


def _limites(desde: date | None, hasta: date | None) -> tuple[datetime | None, datetime | None]:
    """[desde 00:00, hasta+1 00:00) en la zona horaria del negocio."""
    zona = _zona()
    inicio = datetime.combine(desde, datetime.min.time(), tzinfo=zona) if desde else None
    fin = (
        datetime.combine(hasta + timedelta(days=1), datetime.min.time(), tzinfo=zona)
        if hasta else None
    )
    return inicio, fin


def _fecha_local(momento: datetime) -> date:
    # SQLite devuelve fechas sin zona: se guardaron en UTC.
    if momento.tzinfo is None:
        momento = momento.replace(tzinfo=timezone.utc)
    return momento.astimezone(_zona()).date()


def _etiqueta(semana: SemanaISO) -> str:
    """Igual que la columna «Fecha» de la ficha: 03/08/2026 - 09/08/2026."""
    fin = semana.fecha_fin_exclusiva - timedelta(days=1)
    return f"{semana.fecha_inicio:%d/%m/%Y} - {fin:%d/%m/%Y}"


def _semanas(desde: date | None, hasta: date | None, fechas: list[date]) -> list[SemanaISO]:
    """Las semanas del rango pedido; sin rango, las que cubren los datos."""
    desde = desde or (min(fechas) if fechas else None)
    hasta = hasta or (max(fechas) if fechas else None)
    if desde is None or hasta is None:
        return []
    return semanas_iso_en_rango(desde, hasta)


def _fila_semana(semana: SemanaISO) -> dict:
    return {
        "semana": _etiqueta(semana),
        "fecha_inicio": semana.fecha_inicio,
        "fecha_fin": semana.fecha_fin_exclusiva - timedelta(days=1),
    }


def _stock_por_producto(db: Session, corte: datetime) -> list[dict]:
    """Cajas y unidades de cada producto justo antes de `corte`, con su precio.

    Es el desglose de `_stock_a_fecha`: entradas menos salidas del kardex,
    valorizadas a precio de venta. Sumar `cajas × precio_por_caja +
    unidades × precio_por_unidad` de todas las filas da ese mismo total.
    """
    signo = case((TipoMovimiento.naturaleza == "+", 1), else_=-1)
    consulta = (
        select(
            Producto.codigo_sku,
            Producto.nombre.label("producto"),
            func.sum(signo * MovimientoInventario.cantidad).label("cajas"),
            func.sum(signo * MovimientoInventario.unidades).label("unidades"),
            Producto.precio_por_caja,
            Producto.precio_por_unidad,
        )
        .select_from(MovimientoInventario)
        .join(TipoMovimiento, MovimientoInventario.tipo_movimiento_id == TipoMovimiento.id)
        .join(Producto, Producto.id == MovimientoInventario.producto_id)
        .where(MovimientoInventario.fecha_movimiento < corte)
        .group_by(
            Producto.id, Producto.codigo_sku, Producto.nombre,
            Producto.precio_por_caja, Producto.precio_por_unidad,
        )
        .order_by(Producto.codigo_sku)
    )
    return [
        dict(fila) for fila in db.execute(consulta).mappings()
        if fila["cajas"] or fila["unidades"]
    ]


def _inventario_semana(db: Session, semana: SemanaISO, desglose: list[dict]) -> dict:
    """Valor del inventario (S/) al abrir y al cerrar la semana, desde el kardex.

    Agrega a `desglose` una fila por producto y momento, para que el Excel
    pueda mostrar de dónde sale cada total.
    """
    zona = _zona()
    cortes = {
        "inicio": datetime.combine(semana.fecha_inicio, datetime.min.time(), tzinfo=zona),
        "fin": datetime.combine(semana.fecha_fin_exclusiva, datetime.min.time(), tzinfo=zona),
    }
    totales = {}
    for momento, corte in cortes.items():
        total = CERO
        for fila in _stock_por_producto(db, corte):
            desglose.append({"semana": _etiqueta(semana), "momento": momento, **fila})
            total += (
                Decimal(fila["cajas"] or 0) * (fila["precio_por_caja"] or CERO)
                + Decimal(fila["unidades"] or 0) * (fila["precio_por_unidad"] or CERO)
            )
        totales[f"inventario_{momento}_soles"] = total
    return totales


# ═══════════════════════ EI — Exactitud del inventario ═══════════════════════

def exportar_conteos(db: Session, desde: date | None, hasta: date | None) -> dict:
    """Valor de la diferencia (S/) y valor del inventario por semana."""
    inicio, fin = _limites(desde, hasta)
    precio_caja = func.coalesce(Producto.precio_por_caja, 0)
    precio_unidad = func.coalesce(Producto.precio_por_unidad, 0)

    consulta = (
        select(
            Conteo.cerrado_en,
            Conteo.id.label("conteo_id"),
            ConteoDetalle.producto_id.label("_producto_id"),
            Almacen.nombre.label("almacen"),
            Ubicacion.codigo_qr.label("ubicacion"),
            Producto.codigo_sku,
            Producto.nombre.label("producto"),
            ConteoDetalle.cantidad_sistema.label("cajas_sistema"),
            ConteoDetalle.cantidad_fisica.label("cajas_fisicas"),
            ConteoDetalle.diferencia.label("diferencia_cajas"),
            ConteoDetalle.unidades_sistema,
            ConteoDetalle.unidades_fisicas,
            ConteoDetalle.diferencia_unidades,
            Producto.precio_por_caja,
            Producto.precio_por_unidad,
            # La diferencia en cajas y la de latas sueltas, cada una por su
            # precio y en valor absoluto, para que faltante y sobrante no se
            # cancelen. Su suma es la diferencia que usa el EI del sistema.
            (func.abs(ConteoDetalle.diferencia) * precio_caja).label(
                "valor_diferencia_cajas_soles"
            ),
            (func.abs(ConteoDetalle.diferencia_unidades) * precio_unidad).label(
                "valor_diferencia_unidades_soles"
            ),
            (
                func.abs(ConteoDetalle.diferencia) * precio_caja
                + func.abs(ConteoDetalle.diferencia_unidades) * precio_unidad
            ).label("valor_diferencia_soles"),
            (
                ConteoDetalle.cantidad_sistema * precio_caja
                + ConteoDetalle.unidades_sistema * precio_unidad
            ).label("valor_sistema_soles"),
        )
        .select_from(ConteoDetalle)
        .join(Conteo, Conteo.id == ConteoDetalle.conteo_id)
        .join(Producto, Producto.id == ConteoDetalle.producto_id)
        .join(Ubicacion, Ubicacion.id == Conteo.ubicacion_id)
        .join(Almacen, Almacen.id == Ubicacion.almacen_id)
        .where(Conteo.estado == "CERRADO")
        .order_by(Conteo.cerrado_en, Conteo.id, Producto.codigo_sku)
    )
    if inicio:
        consulta = consulta.where(Conteo.cerrado_en >= inicio)
    if fin:
        consulta = consulta.where(Conteo.cerrado_en < fin)

    detalle = []
    productos_por_conteo: dict[int, set[int]] = defaultdict(set)
    for fila in db.execute(consulta).mappings():
        registro = dict(fila)
        cierre = registro.pop("cerrado_en")
        producto_id = registro.pop("_producto_id")
        productos_por_conteo[registro["conteo_id"]].add(producto_id)
        registro["fecha_cierre"] = cierre
        registro["_fecha"] = _fecha_local(cierre)
        detalle.append(registro)

    for registro in detalle:
        registro["incluido_en_ei"] = (
            len(productos_por_conteo[registro["conteo_id"]]) >= settings.ei_min_productos_conteo
        )

    semanal = []
    inventario: list[dict] = []
    for semana in _semanas(desde, hasta, [f["_fecha"] for f in detalle]):
        filas = [f for f in detalle if semana_iso_de(f["_fecha"]) == semana]
        for f in filas:
            f["semana"] = _etiqueta(semana)
        incluidas = [f for f in filas if f["incluido_en_ei"]]
        valor_diferencia = sum((f["valor_diferencia_soles"] for f in incluidas), CERO)
        valor_sistema = sum((f["valor_sistema_soles"] for f in incluidas), CERO)
        ei = (valor_diferencia / valor_sistema) if valor_sistema else None
        semanal.append({
            **_fila_semana(semana),
            "conteos_cerrados": len({f["conteo_id"] for f in incluidas}),
            "valor_diferencia_cajas_soles": sum(
                (f["valor_diferencia_cajas_soles"] for f in incluidas), CERO
            ),
            "valor_diferencia_unidades_soles": sum(
                (f["valor_diferencia_unidades_soles"] for f in incluidas), CERO
            ),
            "valor_diferencia_soles": valor_diferencia,
            "valor_sistema_contado_soles": valor_sistema,
            "ei": ei,
            **_inventario_semana(db, semana, inventario),
        })

    for f in detalle:
        f.pop("_fecha")
    return {"semanal": semanal, "detalle": detalle, "inventario": inventario}


# ═══════════════════════ NCD — Cumplimiento en despachos ═══════════════════════

def exportar_despachos(db: Session, desde: date | None, hasta: date | None) -> dict:
    """Líneas de producto despachadas a tiempo y totales por semana de salida."""
    inicio, fin = _limites(desde, hasta)

    consulta = (
        select(
            Despacho.fecha_real.label("fecha_despacho"),
            Pedido.id.label("pedido_id"),
            Cliente.razon_social.label("cliente"),
            Producto.codigo_sku,
            Producto.nombre.label("producto"),
            PedidoDetalle.cantidad.label("cajas"),
            Pedido.fecha_limite,
            Despacho.cumplio_plazo,
        )
        .select_from(Despacho)
        .join(Pedido, Pedido.id == Despacho.pedido_id)
        .join(Cliente, Cliente.id == Pedido.cliente_id)
        .join(PedidoDetalle, PedidoDetalle.pedido_id == Pedido.id)
        .join(Producto, Producto.id == PedidoDetalle.producto_id)
        .order_by(Despacho.fecha_real, Pedido.id, PedidoDetalle.id)
    )
    if inicio:
        consulta = consulta.where(Despacho.fecha_real >= inicio)
    if fin:
        consulta = consulta.where(Despacho.fecha_real < fin)

    detalle = [
        {**dict(fila), "_fecha": _fecha_local(fila["fecha_despacho"])}
        for fila in db.execute(consulta).mappings()
    ]

    semanal = []
    for semana in _semanas(desde, hasta, [f["_fecha"] for f in detalle]):
        filas = [f for f in detalle if semana_iso_de(f["_fecha"]) == semana]
        for f in filas:
            f["semana"] = _etiqueta(semana)
        semanal.append({
            **_fila_semana(semana),
            "lineas_a_tiempo": sum(1 for f in filas if f["cumplio_plazo"]),
            "lineas": len(filas),
        })

    for f in detalle:
        f.pop("_fecha")
    return {"semanal": semanal, "detalle": detalle}


# ═══════════════════════ RM — Rotación de mercancías ═══════════════════════

def exportar_ventas(db: Session, desde: date | None, hasta: date | None) -> dict:
    """Ventas sin IGV (comprobantes vigentes) e inventario por semana."""
    consulta = (
        select(
            DocumentoVenta.fecha_emision,
            DocumentoVenta.tipo_documento,
            DocumentoVenta.serie,
            DocumentoVenta.numero,
            Cliente.razon_social.label("cliente"),
            DocumentoVenta.subtotal,
        )
        .select_from(DocumentoVenta)
        .join(Cliente, Cliente.id == DocumentoVenta.cliente_id)
        .where(DocumentoVenta.anulado_en.is_(None))
        .order_by(DocumentoVenta.fecha_emision, DocumentoVenta.id)
    )
    if desde:
        consulta = consulta.where(DocumentoVenta.fecha_emision >= desde)
    if hasta:
        consulta = consulta.where(DocumentoVenta.fecha_emision <= hasta)

    detalle = []
    fechas = []
    por_semana: dict[SemanaISO, list[dict]] = defaultdict(list)
    for fila in db.execute(consulta).mappings():
        registro = dict(fila)
        fechas.append(registro["fecha_emision"])
        semana = semana_iso_de(registro["fecha_emision"])
        registro = {
            "semana": _etiqueta(semana),
            **registro,
        }
        detalle.append(registro)
        por_semana[semana].append(registro)

    semanal = []
    inventario: list[dict] = []
    for semana in _semanas(desde, hasta, fechas):
        filas = por_semana.get(semana, [])
        ventas_soles = sum((f["subtotal"] for f in filas), CERO)
        inv = _inventario_semana(db, semana, inventario)
        inv_promedio = (inv["inventario_inicio_soles"] + inv["inventario_fin_soles"]) / 2
        rm = (ventas_soles / inv_promedio) if inv_promedio else None
        semanal.append({
            **_fila_semana(semana),
            "comprobantes": len(filas),
            "ventas_soles": ventas_soles,
            **inv,
            "rm": rm,
        })

    return {"semanal": semanal, "detalle": detalle, "inventario": inventario}
