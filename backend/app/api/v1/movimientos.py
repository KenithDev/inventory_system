"""Registro y consulta del kardex.  Cubre el RF03."""
from __future__ import annotations

import math
import uuid as uuid_pkg
from datetime import datetime
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from app.core.database import get_db
from app.core.deps import administrador_o_gerencia, solo_administrador
from app.models import MovimientoInventario, TipoMovimiento, Usuario
from app.services.lotes import registrar_salida_fefo
from app.services.movimientos import registrar_movimiento

router = APIRouter(prefix="/movimientos", tags=["Movimientos"])


class MovimientoSalida(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    uuid_operacion: uuid_pkg.UUID
    producto_id: int
    codigo_sku: str
    producto: str
    ubicacion_id: int
    #: Código interno de la ubicación. Se conserva para trazabilidad, pero la
    #: interfaz muestra el almacén: es lo que el usuario reconoce.
    ubicacion: str
    almacen: str
    tipo_movimiento_id: int
    tipo: str
    naturaleza: str
    usuario_id: int
    usuario: str
    #: CAJAS movidas. Vale 0 en los movimientos que solo mueven unidades.
    cantidad: Decimal
    #: UNIDADES sueltas movidas. Vale 0 en los movimientos de cajas.
    unidades: int
    #: Precio unitario con IGV en las ventas. El importe de la línea es
    #: cantidad × costo_unitario; no se guarda calculado.
    costo_unitario: Decimal | None
    saldo_posterior: Decimal | None
    fecha_movimiento: datetime
    #: Cuándo entró al sistema; difiere de la anterior en lo importado.
    registrado_en: datetime
    documento_ref: str | None
    observacion: str | None


class PaginaMovimientos(BaseModel):
    items: list[MovimientoSalida]
    total: int
    pagina: int
    tamano: int
    paginas: int


class MovimientoCrear(BaseModel):
    producto_id: int
    ubicacion_id: int
    tipo_movimiento_id: int
    cantidad: Decimal = Field(gt=0, description="Siempre positiva")
    costo_unitario: Decimal | None = Field(default=None, ge=0)
    documento_ref: str | None = Field(default=None, max_length=40)
    observacion: str | None = None
    lote_id: int | None = None
    uuid_operacion: uuid_pkg.UUID | None = None


class SalidaFEFOCrear(BaseModel):
    producto_id: int
    ubicacion_id: int
    tipo_movimiento_id: int
    cantidad: Decimal = Field(gt=0, description="Siempre positiva")
    documento_ref: str | None = Field(
        default=None, max_length=40,
        description="Si no se envía, se genera uno (FEFO-xxxxxxxxxxxx) para agrupar los "
                    "movimientos.",
    )
    observacion: str | None = None


def _a_salida(m: MovimientoInventario) -> MovimientoSalida:
    return MovimientoSalida(
        id=m.id,
        uuid_operacion=m.uuid_operacion,
        producto_id=m.producto_id,
        codigo_sku=m.producto.codigo_sku if m.producto else "",
        producto=m.producto.nombre if m.producto else "",
        ubicacion_id=m.ubicacion_id,
        ubicacion=m.ubicacion.codigo_qr if m.ubicacion else "",
        almacen=m.ubicacion.almacen.nombre if m.ubicacion and m.ubicacion.almacen else "",
        tipo_movimiento_id=m.tipo_movimiento_id,
        tipo=m.tipo_movimiento.nombre if m.tipo_movimiento else "",
        naturaleza=m.tipo_movimiento.naturaleza if m.tipo_movimiento else "",
        usuario_id=m.usuario_id,
        usuario=m.usuario.nombres if m.usuario else "",
        cantidad=m.cantidad,
        unidades=m.unidades,
        costo_unitario=m.costo_unitario,
        saldo_posterior=m.saldo_posterior,
        fecha_movimiento=m.fecha_movimiento,
        registrado_en=m.registrado_en,
        documento_ref=m.documento_ref,
        observacion=m.observacion,
    )


def _con_relaciones(consulta):
    return consulta.options(
        joinedload(MovimientoInventario.producto),
        joinedload(MovimientoInventario.ubicacion),
        joinedload(MovimientoInventario.tipo_movimiento),
        joinedload(MovimientoInventario.usuario),
    )


def _error_422(detalle: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=detalle)


@router.get("", response_model=PaginaMovimientos, summary="Consultar el kardex")
def listar(
    db: Session = Depends(get_db),
    _=Depends(administrador_o_gerencia),
    pagina: int = Query(1, ge=1),
    tamano: int = Query(20, ge=1, le=100),
    producto_id: int | None = Query(None, description="Filtrar por producto"),
    tipo_movimiento_id: int | None = Query(None, description="Filtrar por tipo"),
    desde: datetime | None = Query(None, description="Fecha inicial (inclusive)"),
    hasta: datetime | None = Query(None, description="Fecha final (inclusive)"),
    ubicacion_id: int | None = Query(None, description="Filtrar por ubicación"),
    orden: Literal["movimiento", "registro"] = Query(
        "registro",
        description=(
            "`movimiento`: por la fecha en que ocurrió. "
            "`registro`: por la fecha en que entró al sistema."
        ),
    ),
) -> PaginaMovimientos:
    """Kardex paginado, del más reciente al más antiguo.

    Hay dos formas de leer «lo último» y el kardex guarda ambas fechas: una
    venta de julio importada hoy ocurrió hace semanas pero se registró hace
    un minuto. Por defecto manda la fecha de registro, que es lo que el
    usuario acaba de hacer y espera ver arriba.
    """
    if desde and hasta and desde > hasta:
        raise _error_422("La fecha inicial no puede ser posterior a la final.")

    condiciones = []
    if producto_id is not None:
        condiciones.append(MovimientoInventario.producto_id == producto_id)
    if tipo_movimiento_id is not None:
        condiciones.append(MovimientoInventario.tipo_movimiento_id == tipo_movimiento_id)
    if ubicacion_id is not None:
        condiciones.append(MovimientoInventario.ubicacion_id == ubicacion_id)
    if desde is not None:
        condiciones.append(MovimientoInventario.fecha_movimiento >= desde)
    if hasta is not None:
        condiciones.append(MovimientoInventario.fecha_movimiento <= hasta)

    total = (
        db.scalar(select(func.count()).select_from(MovimientoInventario).where(*condiciones)) or 0
    )

    filas = db.scalars(
        _con_relaciones(select(MovimientoInventario))
        .where(*condiciones)
        .order_by(
            (
                MovimientoInventario.registrado_en.desc()
                if orden == "registro"
                else MovimientoInventario.fecha_movimiento.desc()
            ),
            MovimientoInventario.id.desc(),
        )
        .offset((pagina - 1) * tamano)
        .limit(tamano)
    ).all()

    return PaginaMovimientos(
        items=[_a_salida(m) for m in filas],
        total=total,
        pagina=pagina,
        tamano=tamano,
        paginas=max(1, math.ceil(total / tamano)),
    )


@router.post(
    "",
    response_model=MovimientoSalida,
    status_code=status.HTTP_201_CREATED,
    summary="Registrar un movimiento",
)
def registrar(
    datos: MovimientoCrear,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(solo_administrador),
) -> MovimientoSalida:
    """Inserta una fila en el kardex. El trigger actualiza `stock_actual`."""
    movimiento = registrar_movimiento(
        db,
        producto_id=datos.producto_id,
        ubicacion_id=datos.ubicacion_id,
        tipo_movimiento_id=datos.tipo_movimiento_id,
        cantidad=datos.cantidad,
        usuario_id=usuario.id,
        costo_unitario=datos.costo_unitario,
        documento_ref=datos.documento_ref,
        observacion=datos.observacion,
        lote_id=datos.lote_id,
        uuid_operacion=datos.uuid_operacion,
    )
    return _a_salida(movimiento)


@router.post(
    "/salida-fefo",
    response_model=list[MovimientoSalida],
    status_code=status.HTTP_201_CREATED,
    summary="Registrar una salida repartida FEFO",
)
def registrar_salida_fefo_endpoint(
    datos: SalidaFEFOCrear,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(solo_administrador),
) -> list[MovimientoSalida]:
    """Descuenta primero del lote que vence más pronto (FEFO). Si la cantidad."""
    movimientos = registrar_salida_fefo(
        db,
        producto_id=datos.producto_id,
        ubicacion_id=datos.ubicacion_id,
        tipo_movimiento_id=datos.tipo_movimiento_id,
        cantidad_total=datos.cantidad,
        usuario_id=usuario.id,
        documento_ref=datos.documento_ref,
        observacion=datos.observacion,
    )
    return [_a_salida(m) for m in movimientos]


@router.get("/tipos", response_model=list[dict], summary="Listar los tipos de movimiento")
def listar_tipos(db: Session = Depends(get_db), _=Depends(administrador_o_gerencia)) -> list[dict]:
    """Catálogo para poblar el desplegable del formulario de registro."""
    tipos = db.scalars(
        select(TipoMovimiento).where(TipoMovimiento.activo.is_(True)).order_by(TipoMovimiento.codigo)
    ).all()
    return [
        {
            "id": t.id,
            "codigo": t.codigo,
            "nombre": t.nombre,
            "naturaleza": t.naturaleza,
            "es_entrada": t.naturaleza == "+",
        }
        for t in tipos
    ]
