"""Lógica de negocio del conteo físico de inventario y su cierre.  RF15."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from app.core.consultas import asegurar_estado, obtener_o_404
from app.core.errores import ErrorInterno, ReferenciaInvalida
from app.models import Conteo, ConteoDetalle, Lote, Producto, StockActual, TipoMovimiento
from app.services.lotes import _seleccionar_lotes_fefo
from app.services.movimientos import _construir_movimiento

CODIGO_AJUSTE_ENTRADA = "ENT_AJUSTE"
CODIGO_AJUSTE_SALIDA = "SAL_AJUSTE"


def _con_relaciones(consulta):
    return consulta.options(
        joinedload(Conteo.ubicacion),
        joinedload(Conteo.iniciado_por_usuario),
        joinedload(Conteo.cerrado_por_usuario),
        joinedload(Conteo.detalles).joinedload(ConteoDetalle.producto),
        joinedload(Conteo.detalles).joinedload(ConteoDetalle.capturado_por_usuario),
    )


def capturar_detalle_conteo(
    db: Session,
    *,
    conteo_id: int,
    producto_id: int,
    cantidad_fisica: Decimal,
    usuario_id: int,
    unidades_fisicas: int = 0,
) -> ConteoDetalle:
    """Guarda lo contado y, en el mismo instante, lee `stock_actual`.

    Se cuentan dos cosas distintas: las CAJAS cerradas y las UNIDADES sueltas
    de cajas ya abiertas. Cuadrar solo las cajas dejaría fuera cualquier
    pérdida de latas sueltas, que es justo donde más se pierde.
    """
    conteo = obtener_o_404(db, Conteo, conteo_id, "el conteo")
    asegurar_estado(
        conteo, "estado", "ABIERTO", f"El conteo {conteo_id}", sufijo="y no admite capturas"
    )

    producto = db.scalar(select(Producto).where(Producto.id == producto_id))
    if producto is None:
        raise ReferenciaInvalida(f"No existe el producto con id {producto_id}.")
    if not producto.activo:
        raise ReferenciaInvalida(f"El producto '{producto.codigo_sku}' está desactivado.")

    saldos = db.execute(
        select(
            func.coalesce(func.sum(StockActual.cantidad), 0),
            func.coalesce(func.sum(StockActual.unidades_sueltas), 0),
        ).where(
            StockActual.producto_id == producto_id,
            StockActual.ubicacion_id == conteo.ubicacion_id,
        )
    ).one()
    cantidad_sistema = Decimal(saldos[0])
    unidades_sistema = int(saldos[1])
    diferencia = cantidad_fisica - cantidad_sistema
    diferencia_unidades = unidades_fisicas - unidades_sistema

    detalle = db.scalar(
        select(ConteoDetalle).where(
            ConteoDetalle.conteo_id == conteo_id,
            ConteoDetalle.producto_id == producto_id,
        )
    )
    if detalle is None:
        detalle = ConteoDetalle(conteo_id=conteo_id, producto_id=producto_id)
        db.add(detalle)

    detalle.cantidad_sistema = cantidad_sistema
    detalle.cantidad_fisica = cantidad_fisica
    detalle.diferencia = diferencia
    detalle.unidades_sistema = unidades_sistema
    detalle.unidades_fisicas = unidades_fisicas
    detalle.diferencia_unidades = diferencia_unidades
    detalle.capturado_por = usuario_id
    detalle.capturado_en = datetime.now(timezone.utc)

    db.commit()
    db.refresh(detalle)

    completo = db.scalar(
        select(ConteoDetalle)
        .options(
            joinedload(ConteoDetalle.producto), joinedload(ConteoDetalle.capturado_por_usuario)
        )
        .where(ConteoDetalle.id == detalle.id)
    )
    return completo or detalle


def _ajustar_unidades_sueltas(
    db: Session,
    *,
    detalle: ConteoDetalle,
    conteo: Conteo,
    tipo_id: int,
    usuario_id: int,
    documento: str,
    observacion: str,
) -> None:
    """Corrige las latas sueltas sobre el lote que ya las tenía abiertas."""
    lote_id = db.scalar(
        select(StockActual.lote_id)
        .where(
            StockActual.producto_id == detalle.producto_id,
            StockActual.ubicacion_id == conteo.ubicacion_id,
            StockActual.unidades_sueltas > 0,
        )
        .order_by(StockActual.unidades_sueltas.desc())
        .limit(1)
    )

    # Si aparecen latas de un lote que el sistema creía cerrado, no hay dónde
    # imputarlas: se avisa en lugar de inventar un lote.
    if lote_id is None and detalle.producto.requiere_lote:
        raise ReferenciaInvalida(
            f"'{detalle.producto.codigo_sku}' tiene {detalle.unidades_fisicas} unidades "
            "sueltas contadas pero ninguna caja abierta en el sistema. Abre una caja "
            "del lote correspondiente antes de cerrar el conteo."
        )

    movimiento = _construir_movimiento(
        db,
        producto_id=detalle.producto_id,
        ubicacion_id=conteo.ubicacion_id,
        tipo_movimiento_id=tipo_id,
        cantidad=Decimal(0),
        unidades=abs(detalle.diferencia_unidades),
        usuario_id=usuario_id,
        documento_ref=documento,
        observacion=observacion,
        lote_id=lote_id,
    )
    db.flush()
    # Si la línea no ajusta cajas, este es su movimiento de referencia.
    if detalle.diferencia == 0:
        detalle.movimiento_id = movimiento.id


def cerrar_conteo(
    db: Session, *, conteo_id: int, usuario_id: int, cerrado_en: datetime | None = None
) -> Conteo:
    """Por cada línea con diferencia distinta de cero, inserta un movimiento."""
    conteo = obtener_o_404(
        db, Conteo, conteo_id, "el conteo", consulta=_con_relaciones(select(Conteo))
    )
    asegurar_estado(conteo, "estado", "ABIERTO", f"El conteo {conteo_id}")
    if not conteo.detalles:
        raise ReferenciaInvalida(
            "El conteo no tiene ningún producto capturado: no hay nada que cerrar."
        )

    tipo_entrada = db.scalar(
        select(TipoMovimiento).where(TipoMovimiento.codigo == CODIGO_AJUSTE_ENTRADA)
    )
    tipo_salida = db.scalar(
        select(TipoMovimiento).where(TipoMovimiento.codigo == CODIGO_AJUSTE_SALIDA)
    )
    if tipo_entrada is None or tipo_salida is None:
        raise ErrorInterno(
            "Faltan los tipos de movimiento de ajuste "
            "(ENT_AJUSTE/SAL_AJUSTE) en el catálogo."
        )

    lote_ajuste_id: int | None = None

    for detalle in conteo.detalles:
        documento = f"CONTEO-{conteo.id}"
        observacion = f"Ajuste por conteo físico #{conteo.id}"

        # Las unidades sueltas se ajustan aparte: van sobre el mismo lote que
        # se abrió, así que no entran en el reparto FEFO de las cajas.
        if detalle.diferencia_unidades != 0:
            _ajustar_unidades_sueltas(
                db,
                detalle=detalle,
                conteo=conteo,
                tipo_id=(
                    tipo_entrada.id if detalle.diferencia_unidades > 0 else tipo_salida.id
                ),
                usuario_id=usuario_id,
                documento=documento,
                observacion=observacion,
            )

        if detalle.diferencia == 0:
            continue

        if detalle.diferencia > 0:
            tipo = tipo_entrada
            lote_id = None
            if detalle.producto.requiere_lote:
                if lote_ajuste_id is None:
                    lote_ajuste = Lote(
                        producto_id=detalle.producto_id,
                        codigo_lote=f"AJUSTE-CONTEO-{conteo.id}",
                        cantidad_inicial=Decimal("0"),
                    )
                    db.add(lote_ajuste)
                    db.flush()
                    lote_ajuste_id = lote_ajuste.id
                lote_id = lote_ajuste_id
            movimiento = _construir_movimiento(
                db, producto_id=detalle.producto_id, ubicacion_id=conteo.ubicacion_id,
                tipo_movimiento_id=tipo.id, cantidad=abs(detalle.diferencia),
                usuario_id=usuario_id, documento_ref=documento, observacion=observacion,
                lote_id=lote_id,
            )
            db.flush()
            detalle.movimiento_id = movimiento.id
            continue

        if not detalle.producto.requiere_lote:
            movimiento = _construir_movimiento(
                db, producto_id=detalle.producto_id, ubicacion_id=conteo.ubicacion_id,
                tipo_movimiento_id=tipo_salida.id, cantidad=abs(detalle.diferencia),
                usuario_id=usuario_id, documento_ref=documento, observacion=observacion,
            )
            db.flush()
            detalle.movimiento_id = movimiento.id
            continue

        asignaciones = _seleccionar_lotes_fefo(
            db, detalle.producto_id, conteo.ubicacion_id, abs(detalle.diferencia)
        )
        ultimo_movimiento = None
        for asignacion in asignaciones:
            ultimo_movimiento = _construir_movimiento(
                db, producto_id=detalle.producto_id, ubicacion_id=conteo.ubicacion_id,
                tipo_movimiento_id=tipo_salida.id, cantidad=asignacion.cantidad,
                usuario_id=usuario_id, documento_ref=documento, observacion=observacion,
                lote_id=asignacion.lote_id,
            )
        db.flush()
        detalle.movimiento_id = ultimo_movimiento.id if ultimo_movimiento else None

    conteo.estado = "CERRADO"
    conteo.cerrado_por = usuario_id
    conteo.cerrado_en = cerrado_en or datetime.now(timezone.utc)

    db.commit()

    return obtener_o_404(
        db, Conteo, conteo.id, "el conteo", consulta=_con_relaciones(select(Conteo))
    )
