"""Sincronización de movimientos capturados sin conexión. RF07."""
from __future__ import annotations

import uuid as uuid_pkg
from datetime import datetime
from decimal import Decimal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import administrador_o_almacen
from app.core.errores import (
    DuplicadoConcurrente,
    ErrorDominio,
    ReferenciaInvalida,
    interpretar_error_integridad,
)
from app.models import Dispositivo, MovimientoInventario, SyncLog, Usuario
from app.services.movimientos import _construir_movimiento, validar_referencias

router = APIRouter(prefix="/sync", tags=["Sincronización"])

TAMANO_MAXIMO_LOTE = 100


class MovimientoLote(BaseModel):
    uuid_operacion: uuid_pkg.UUID
    producto_id: int
    ubicacion_id: int
    tipo_movimiento_id: int
    cantidad: Decimal = Field(gt=0, description="Siempre positiva")
    costo_unitario: Decimal | None = Field(default=None, ge=0)
    documento_ref: str | None = Field(default=None, max_length=40)
    observacion: str | None = None
    lote_id: int | None = None
    encolado_en: datetime | None = None


class LoteSincronizacion(BaseModel):
    movimientos: list[MovimientoLote] = Field(min_length=1, max_length=TAMANO_MAXIMO_LOTE)
    dispositivo_uuid: uuid_pkg.UUID | None = None


class ResultadoItem(BaseModel):
    uuid_operacion: uuid_pkg.UUID
    estado: str
    movimiento_id: int | None = None
    mensaje: str | None = None


class ResultadoLote(BaseModel):
    resultados: list[ResultadoItem]


@router.post("/movimientos", response_model=ResultadoLote, summary="Sincronizar un lote offline")
def sincronizar(
    lote: LoteSincronizacion,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(administrador_o_almacen),
) -> ResultadoLote:
    """Procesa el lote ítem por ítem; un uuid repetido se ignora (idempotencia)."""
    dispositivo_id = None
    if lote.dispositivo_uuid is not None:
        dispositivo_id = db.scalar(
            select(Dispositivo.id).where(Dispositivo.uuid_dispositivo == lote.dispositivo_uuid)
        )

    resultados = [_procesar_item(db, item, dispositivo_id, usuario.id) for item in lote.movimientos]
    return ResultadoLote(resultados=resultados)


def _procesar_item(
    db: Session, item: MovimientoLote, dispositivo_id: int | None, usuario_id: int
) -> ResultadoItem:
    try:
        producto = validar_referencias(
            db, item.producto_id, item.ubicacion_id, item.tipo_movimiento_id
        )
        if producto.requiere_lote and item.lote_id is None:
            raise ReferenciaInvalida(
                f"El producto '{producto.codigo_sku}' exige indicar un lote (lote_id) "
                "en cada movimiento."
            )
    except ErrorDominio as exc:
        _registrar_log(db, item, dispositivo_id, "ERROR", exc.detalle)
        return ResultadoItem(
            uuid_operacion=item.uuid_operacion, estado="ERROR", mensaje=exc.detalle
        )

    movimiento = _construir_movimiento(
        db,
        producto_id=item.producto_id,
        ubicacion_id=item.ubicacion_id,
        tipo_movimiento_id=item.tipo_movimiento_id,
        lote_id=item.lote_id,
        usuario_id=usuario_id,
        cantidad=item.cantidad,
        costo_unitario=item.costo_unitario,
        documento_ref=item.documento_ref,
        observacion=item.observacion,
        uuid_operacion=item.uuid_operacion,
    )

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        error = interpretar_error_integridad(exc)

        if isinstance(error, DuplicadoConcurrente):
            existente_id = db.scalar(
                select(MovimientoInventario.id).where(
                    MovimientoInventario.uuid_operacion == item.uuid_operacion
                )
            )
            _registrar_log(db, item, dispositivo_id, "DUPLICADO", "uuid_operacion ya registrado")
            return ResultadoItem(
                uuid_operacion=item.uuid_operacion, estado="DUPLICADO", movimiento_id=existente_id
            )

        _registrar_log(db, item, dispositivo_id, "ERROR", error.detalle)
        return ResultadoItem(
            uuid_operacion=item.uuid_operacion, estado="ERROR", mensaje=error.detalle
        )

    _registrar_log(db, item, dispositivo_id, "REGISTRADO", None)
    return ResultadoItem(
        uuid_operacion=item.uuid_operacion, estado="REGISTRADO", movimiento_id=movimiento.id
    )


def _registrar_log(
    db: Session,
    item: MovimientoLote,
    dispositivo_id: int | None,
    estado: str,
    mensaje_error: str | None,
) -> None:
    db.add(SyncLog(
        uuid_operacion=item.uuid_operacion,
        dispositivo_id=dispositivo_id,
        encolado_en=item.encolado_en,
        estado=estado,
        mensaje_error=mensaje_error,
    ))
    db.commit()
