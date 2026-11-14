"""Lógica de negocio del kardex.  Cubre el RF03, RF05 y RF07."""
from __future__ import annotations

import logging
import uuid as uuid_pkg
from datetime import datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.core.errores import DuplicadoConcurrente, ReferenciaInvalida, interpretar_error_integridad
from app.models import MovimientoInventario, Producto, TipoMovimiento, Ubicacion
from app.services.push import notificar_pendientes

logger = logging.getLogger(__name__)


def validar_referencias(
    db: Session, producto_id: int, ubicacion_id: int, tipo_movimiento_id: int
) -> Producto:
    """Valida que producto/ubicación/tipo existan (y el producto esté activo)."""
    producto = db.scalar(select(Producto).where(Producto.id == producto_id))
    if producto is None:
        raise ReferenciaInvalida(f"No existe el producto con id {producto_id}.")
    if not producto.activo:
        raise ReferenciaInvalida(
            f"El producto '{producto.codigo_sku}' está desactivado: no admite movimientos."
        )

    if db.scalar(select(Ubicacion).where(Ubicacion.id == ubicacion_id)) is None:
        raise ReferenciaInvalida(f"No existe la ubicación con id {ubicacion_id}.")

    if db.scalar(select(TipoMovimiento).where(TipoMovimiento.id == tipo_movimiento_id)) is None:
        raise ReferenciaInvalida(f"No existe el tipo de movimiento con id {tipo_movimiento_id}.")

    return producto


def _con_relaciones(consulta):
    return consulta.options(
        joinedload(MovimientoInventario.producto),
        joinedload(MovimientoInventario.ubicacion).joinedload(Ubicacion.almacen),
        joinedload(MovimientoInventario.tipo_movimiento),
        joinedload(MovimientoInventario.usuario),
    )


def _construir_movimiento(
    db: Session,
    *,
    producto_id: int,
    ubicacion_id: int,
    tipo_movimiento_id: int,
    cantidad: Decimal,
    usuario_id: int,
    costo_unitario: Decimal | None = None,
    documento_ref: str | None = None,
    observacion: str | None = None,
    lote_id: int | None = None,
    uuid_operacion: uuid_pkg.UUID | None = None,
    fecha_movimiento: datetime | None = None,
    unidades: int = 0,
) -> MovimientoInventario:
    """Arma e inserta (`db.add`, sin `commit`) una fila del kardex.

    `fecha_movimiento` solo se pasa al cargar algo del pasado (importación de
    ventas): sin él la base pone `now()`, que es lo correcto cuando el
    movimiento se registra en el momento en que ocurre. `registrado_en`
    siempre queda con la hora de la carga.
    """
    movimiento = MovimientoInventario(
        uuid_operacion=uuid_operacion or uuid_pkg.uuid4(),
        producto_id=producto_id,
        ubicacion_id=ubicacion_id,
        tipo_movimiento_id=tipo_movimiento_id,
        lote_id=lote_id,
        usuario_id=usuario_id,
        cantidad=cantidad,
        unidades=unidades,
        costo_unitario=costo_unitario,
        documento_ref=documento_ref,
        observacion=observacion,
    )
    if fecha_movimiento is not None:
        movimiento.fecha_movimiento = fecha_movimiento
    db.add(movimiento)
    return movimiento


def registrar_movimiento(
    db: Session,
    *,
    producto_id: int,
    ubicacion_id: int,
    tipo_movimiento_id: int,
    cantidad: Decimal,
    usuario_id: int,
    costo_unitario: Decimal | None = None,
    documento_ref: str | None = None,
    observacion: str | None = None,
    lote_id: int | None = None,
    uuid_operacion: uuid_pkg.UUID | None = None,
) -> MovimientoInventario:
    """Inserta una fila en el kardex y devuelve el movimiento con sus."""
    producto = validar_referencias(db, producto_id, ubicacion_id, tipo_movimiento_id)
    if producto.requiere_lote and lote_id is None:
        raise ReferenciaInvalida(
            f"El producto '{producto.codigo_sku}' exige indicar un lote (lote_id) "
            "en cada movimiento. Para una salida sin lote elegido a mano, usa "
            "POST /movimientos/salida-fefo — descuenta el lote que vence primero."
        )

    movimiento = _construir_movimiento(
        db,
        producto_id=producto_id,
        ubicacion_id=ubicacion_id,
        tipo_movimiento_id=tipo_movimiento_id,
        cantidad=cantidad,
        usuario_id=usuario_id,
        costo_unitario=costo_unitario,
        documento_ref=documento_ref,
        observacion=observacion,
        lote_id=lote_id,
        uuid_operacion=uuid_operacion,
    )

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        error = interpretar_error_integridad(exc)
        if isinstance(error, DuplicadoConcurrente):
            existente = db.scalar(
                _con_relaciones(select(MovimientoInventario)).where(
                    MovimientoInventario.uuid_operacion == movimiento.uuid_operacion
                )
            )
            if existente is not None:
                raise DuplicadoConcurrente(
                    f"El movimiento {movimiento.uuid_operacion} ya estaba registrado "
                    f"(id {existente.id}). No se duplicó."
                ) from exc
        raise error from exc

    db.refresh(movimiento)

    try:
        if notificar_pendientes(db):
            db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.exception("El movimiento se registró, pero falló el envío de notificaciones.")

    completo = db.scalar(
        _con_relaciones(select(MovimientoInventario)).where(
            MovimientoInventario.id == movimiento.id
        )
    )
    return completo or movimiento
