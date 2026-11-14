"""Lotes de producción y su existencia viva."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import administrador_o_gerencia, solo_administrador
from app.models import Lote, Usuario
from app.services.administracion import corregir_cantidad_lote
from app.services.lotes import (
    LineaProduccion,
    abrir_caja,
    lotes_con_existencia,
    registrar_produccion,
    registrar_produccion_multiple,
)

router = APIRouter(prefix="/lotes", tags=["Lotes"])


class LoteSalida(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    producto_id: int
    codigo_sku: str
    producto: str
    codigo_lote: str
    fecha_produccion: date | None
    fecha_vencimiento: date | None
    cantidad_inicial: Decimal
    #: CAJAS cerradas que quedan del lote.
    existencia: Decimal
    #: UNIDADES sueltas: solo hay si alguien abrió una caja de este lote.
    unidades_sueltas: int
    unidades_por_caja: int | None
    #: Agrupa los lotes de una misma corrida (PROD-AAAAMMDD-###).
    referencia_produccion: str | None
    dias_para_vencer: int | None


class AperturaCaja(BaseModel):
    ubicacion_id: int
    cajas: int = Field(default=1, gt=0, description="Cuántas cajas se abren")
    observacion: str | None = None


class AperturaSalida(BaseModel):
    lote_id: int
    codigo_lote: str
    producto: str
    codigo_sku: str
    cajas_abiertas: int
    unidades_obtenidas: int
    unidades_por_caja: int
    documento_ref: str


class LineaProduccionEntrada(BaseModel):
    producto_id: int
    #: CAJAS producidas de ese producto.
    cantidad: Decimal = Field(gt=0)
    fecha_vencimiento: date | None = None
    costo_unitario: Decimal | None = Field(default=None, ge=0)


class ProduccionCrear(BaseModel):
    """Una corrida de producción completa: varios productos de una vez."""

    ubicacion_id: int
    fecha_produccion: date
    lineas: list[LineaProduccionEntrada] = Field(min_length=1)
    observacion: str | None = None


class ProduccionSalida(BaseModel):
    #: Código que agrupa la corrida. Cada producto conserva su propio lote.
    referencia: str
    fecha_produccion: date
    lotes: list[LoteSalida]


class LoteCrear(BaseModel):
    producto_id: int
    ubicacion_id: int
    cantidad: Decimal = Field(gt=0)
    fecha_produccion: date
    fecha_vencimiento: date | None = None
    costo_unitario: Decimal | None = Field(default=None, ge=0)
    documento_ref: str | None = Field(default=None, max_length=40)
    observacion: str | None = None


def _a_salida(
    lote: Lote, existencia: Decimal, hoy: date, unidades_sueltas: int = 0
) -> LoteSalida:
    dias_para_vencer = (lote.fecha_vencimiento - hoy).days if lote.fecha_vencimiento else None
    return LoteSalida(
        id=lote.id,
        producto_id=lote.producto_id,
        codigo_sku=lote.producto.codigo_sku if lote.producto else "",
        producto=lote.producto.nombre if lote.producto else "",
        codigo_lote=lote.codigo_lote,
        fecha_produccion=lote.fecha_produccion,
        fecha_vencimiento=lote.fecha_vencimiento,
        cantidad_inicial=lote.cantidad_inicial,
        existencia=existencia,
        unidades_sueltas=unidades_sueltas,
        unidades_por_caja=lote.producto.unidades_por_caja if lote.producto else None,
        referencia_produccion=lote.referencia_produccion,
        dias_para_vencer=dias_para_vencer,
    )


@router.post("", response_model=LoteSalida, status_code=201, summary="Registrar producción")
def crear(
    datos: LoteCrear,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(solo_administrador),
) -> LoteSalida:
    """Crea el lote y su movimiento ENT_PRODUCCION en una sola transacción."""
    lote = registrar_produccion(
        db,
        producto_id=datos.producto_id,
        ubicacion_id=datos.ubicacion_id,
        cantidad=datos.cantidad,
        fecha_produccion=datos.fecha_produccion,
        fecha_vencimiento=datos.fecha_vencimiento,
        usuario_id=usuario.id,
        costo_unitario=datos.costo_unitario,
        documento_ref=datos.documento_ref,
        observacion=datos.observacion,
    )
    return _a_salida(lote, existencia=datos.cantidad, hoy=date.today())


@router.post(
    "/produccion",
    response_model=ProduccionSalida,
    status_code=201,
    summary="Registrar una producción con varios productos",
)
def crear_produccion(
    datos: ProduccionCrear,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(solo_administrador),
) -> ProduccionSalida:
    """Crea un lote por producto y los agrupa bajo una misma referencia.

    Se separan porque cada producto vence distinto y el FEFO trabaja por
    producto; la referencia solo dice que salieron de la misma jornada.
    """
    referencia, lotes = registrar_produccion_multiple(
        db,
        ubicacion_id=datos.ubicacion_id,
        fecha_produccion=datos.fecha_produccion,
        lineas=[
            LineaProduccion(
                producto_id=linea.producto_id,
                cantidad=linea.cantidad,
                fecha_vencimiento=linea.fecha_vencimiento,
                costo_unitario=linea.costo_unitario,
            )
            for linea in datos.lineas
        ],
        usuario_id=usuario.id,
        observacion=datos.observacion,
    )
    hoy = date.today()
    return ProduccionSalida(
        referencia=referencia,
        fecha_produccion=datos.fecha_produccion,
        lotes=[_a_salida(lote, lote.cantidad_inicial, hoy) for lote in lotes],
    )


class LoteEditar(BaseModel):
    """Corrección de las cajas producidas de un lote ya registrado."""

    cantidad_inicial: Decimal = Field(..., ge=0, description="Cajas producidas")


@router.patch(
    "/{lote_id}",
    response_model=LoteSalida,
    summary="Corregir las cajas de un lote (solo administrador)",
)
def editar(
    lote_id: int,
    datos: LoteEditar,
    db: Session = Depends(get_db),
    _: Usuario = Depends(solo_administrador),
) -> LoteSalida:
    """Cambia lo producido y arrastra la existencia por la diferencia.

    No genera movimiento de kardex: es una corrección de administrador para
    cuadrar un lote mal tecleado. Se rechaza si dejaría el stock en negativo.
    """
    lote = corregir_cantidad_lote(db, lote_id=lote_id, cantidad_inicial=datos.cantidad_inicial)
    existencias = lotes_con_existencia(db, producto_id=lote.producto_id)
    for fila, cajas, sueltas in existencias:
        if fila.id == lote.id:
            return _a_salida(lote, cajas, date.today(), unidades_sueltas=sueltas)
    return _a_salida(lote, Decimal(0), date.today())


@router.get("", response_model=list[LoteSalida], summary="Listar lotes con su existencia")
def listar(
    db: Session = Depends(get_db),
    _=Depends(administrador_o_gerencia),
    producto_id: int | None = Query(None, description="Filtrar por producto"),
    referencia_produccion: str | None = Query(
        None, description="Solo los lotes de esa corrida de producción"
    ),
) -> list[LoteSalida]:
    """Lotes con su existencia viva (suma de stock_actual entre."""
    hoy = date.today()
    return [
        _a_salida(lote, existencia, hoy, sueltas)
        for lote, existencia, sueltas in lotes_con_existencia(
            db, producto_id=producto_id, referencia_produccion=referencia_produccion
        )
    ]


@router.get(
    "/por-vencer", response_model=list[LoteSalida], summary="Lotes próximos a vencer"
)
def por_vencer(
    db: Session = Depends(get_db),
    _=Depends(administrador_o_gerencia),
    dias: int = Query(30, ge=1, le=365, description="Ventana de días hacia adelante"),
) -> list[LoteSalida]:
    """Lotes con existencia que vencen dentro de `dias` días."""
    hoy = date.today()
    return [
        _a_salida(lote, existencia, hoy, sueltas)
        for lote, existencia, sueltas in lotes_con_existencia(db, dias_max=dias, hoy=hoy)
        # Un lote del que solo quedan unidades sueltas sigue contando.
        if existencia > 0 or sueltas > 0
    ]


@router.post(
    "/{lote_id}/abrir-caja",
    response_model=AperturaSalida,
    status_code=201,
    summary="Abrir cajas de un lote para vender por unidad",
)
def abrir(
    lote_id: int,
    datos: AperturaCaja,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(solo_administrador),
) -> AperturaSalida:
    """Convierte cajas cerradas en unidades sueltas del mismo lote.

    El stock pasa de "N cajas" a "N-1 cajas + M unidades". Las unidades
    conservan el lote, así que siguen respetando su fecha de vencimiento.
    """
    return AperturaSalida(
        **abrir_caja(
            db,
            lote_id=lote_id,
            ubicacion_id=datos.ubicacion_id,
            usuario_id=usuario.id,
            cajas=datos.cajas,
            observacion=datos.observacion,
        )
    )
