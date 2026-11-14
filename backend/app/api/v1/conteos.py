"""Conteo físico de inventario y su cierre.  RF15."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.core.consultas import asegurar_existe, obtener_o_404
from app.core.database import get_db
from app.core.deps import administrador_o_almacen
from app.core.paginacion import Pagina, ParametrosPagina, paginar
from app.models import Conteo, ConteoDetalle, Ubicacion, Usuario
from app.services.conteos import capturar_detalle_conteo, cerrar_conteo

router = APIRouter(prefix="/conteos", tags=["Conteos"])

ESTADOS_CONTEO_VALIDOS = {"ABIERTO", "CERRADO"}


class ConteoDetalleSalida(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    producto_id: int
    codigo_sku: str
    producto: str
    #: CAJAS cerradas.
    cantidad_sistema: Decimal
    cantidad_fisica: Decimal
    diferencia: Decimal
    #: UNIDADES sueltas de cajas ya abiertas.
    unidades_sistema: int
    unidades_fisicas: int
    diferencia_unidades: int
    movimiento_id: int | None
    capturado_por: int
    capturado_por_nombre: str
    capturado_en: datetime


class ConteoSalida(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    ubicacion_id: int
    ubicacion: str
    estado: str
    observacion: str | None
    iniciado_por: int
    iniciado_por_nombre: str
    iniciado_en: datetime
    cerrado_por: int | None
    cerrado_por_nombre: str | None
    cerrado_en: datetime | None
    detalles: list[ConteoDetalleSalida]


class ConteoCrear(BaseModel):
    ubicacion_id: int
    observacion: str | None = Field(default=None)
    iniciado_en: datetime | None = Field(
        default=None, description="Si se omite, se usa el momento actual."
    )


class ConteoCerrar(BaseModel):
    cerrado_en: datetime | None = Field(
        default=None, description="Si se omite, se usa el momento actual."
    )


class ConteoDetalleCrear(BaseModel):
    producto_id: int
    cantidad_fisica: Decimal = Field(ge=0, description="Cajas cerradas contadas")
    unidades_fisicas: int = Field(default=0, ge=0, description="Latas sueltas contadas")


def _con_relaciones(consulta):
    return consulta.options(
        joinedload(Conteo.ubicacion),
        joinedload(Conteo.iniciado_por_usuario),
        joinedload(Conteo.cerrado_por_usuario),
        joinedload(Conteo.detalles).joinedload(ConteoDetalle.producto),
        joinedload(Conteo.detalles).joinedload(ConteoDetalle.capturado_por_usuario),
    )


def _a_salida_detalle(d: ConteoDetalle) -> ConteoDetalleSalida:
    return ConteoDetalleSalida(
        id=d.id,
        producto_id=d.producto_id,
        codigo_sku=d.producto.codigo_sku if d.producto else "",
        producto=d.producto.nombre if d.producto else "",
        cantidad_sistema=d.cantidad_sistema,
        cantidad_fisica=d.cantidad_fisica,
        diferencia=d.diferencia,
        unidades_sistema=d.unidades_sistema,
        unidades_fisicas=d.unidades_fisicas,
        diferencia_unidades=d.diferencia_unidades,
        movimiento_id=d.movimiento_id,
        capturado_por=d.capturado_por,
        capturado_por_nombre=d.capturado_por_usuario.nombres if d.capturado_por_usuario else "",
        capturado_en=d.capturado_en,
    )


def _a_salida(c: Conteo) -> ConteoSalida:
    return ConteoSalida(
        id=c.id,
        ubicacion_id=c.ubicacion_id,
        ubicacion=c.ubicacion.codigo_qr if c.ubicacion else "",
        estado=c.estado,
        observacion=c.observacion,
        iniciado_por=c.iniciado_por,
        iniciado_por_nombre=c.iniciado_por_usuario.nombres if c.iniciado_por_usuario else "",
        iniciado_en=c.iniciado_en,
        cerrado_por=c.cerrado_por,
        cerrado_por_nombre=c.cerrado_por_usuario.nombres if c.cerrado_por_usuario else None,
        cerrado_en=c.cerrado_en,
        detalles=[
            _a_salida_detalle(d)
            for d in sorted(c.detalles, key=lambda d: d.capturado_en)
        ],
    )


def _obtener_conteo(db: Session, conteo_id: int) -> Conteo:
    return obtener_o_404(
        db, Conteo, conteo_id, "el conteo", consulta=_con_relaciones(select(Conteo))
    )


@router.get("", response_model=Pagina[ConteoSalida], summary="Listar conteos")
def listar(
    db: Session = Depends(get_db),
    _=Depends(administrador_o_almacen),
    parametros: ParametrosPagina = Depends(),
    estado: str | None = Query(None, description="ABIERTO o CERRADO"),
    ubicacion_id: int | None = Query(None),
) -> Pagina[ConteoSalida]:
    if estado is not None and estado.upper() not in ESTADOS_CONTEO_VALIDOS:
        opciones = ", ".join(sorted(ESTADOS_CONTEO_VALIDOS))
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Estado inválido. Debe ser uno de: {opciones}.",
        )

    condiciones = []
    if estado is not None:
        condiciones.append(Conteo.estado == estado.upper())
    if ubicacion_id is not None:
        condiciones.append(Conteo.ubicacion_id == ubicacion_id)

    consulta_items = _con_relaciones(select(Conteo)).order_by(
        Conteo.iniciado_en.desc(), Conteo.id.desc()
    )
    return paginar(
        db, Conteo, parametros,
        condiciones=condiciones, consulta_items=consulta_items, transformar=_a_salida,
    )


@router.get("/{conteo_id}", response_model=ConteoSalida, summary="Ver un conteo")
def ver(
    conteo_id: int,
    db: Session = Depends(get_db),
    _=Depends(administrador_o_almacen),
) -> ConteoSalida:
    return _a_salida(_obtener_conteo(db, conteo_id))


@router.post(
    "", response_model=ConteoSalida, status_code=status.HTTP_201_CREATED, summary="Crear un conteo"
)
def crear(
    datos: ConteoCrear,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(administrador_o_almacen),
) -> ConteoSalida:
    asegurar_existe(db, Ubicacion, datos.ubicacion_id, "la ubicación")

    conteo = Conteo(
        ubicacion_id=datos.ubicacion_id,
        observacion=datos.observacion,
        estado="ABIERTO",
        iniciado_por=usuario.id,
    )
    if datos.iniciado_en is not None:
        conteo.iniciado_en = datos.iniciado_en
    db.add(conteo)
    db.commit()

    return _a_salida(_obtener_conteo(db, conteo.id))


@router.post(
    "/{conteo_id}/detalle",
    response_model=ConteoDetalleSalida,
    status_code=status.HTTP_201_CREATED,
    summary="Capturar (o corregir) el conteo físico de un producto",
)
def capturar_detalle(
    conteo_id: int,
    datos: ConteoDetalleCrear,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(administrador_o_almacen),
) -> ConteoDetalleSalida:
    """Cierra el conteo y genera los ajustes de inventario."""
    detalle = capturar_detalle_conteo(
        db,
        conteo_id=conteo_id,
        producto_id=datos.producto_id,
        cantidad_fisica=datos.cantidad_fisica,
        unidades_fisicas=datos.unidades_fisicas,
        usuario_id=usuario.id,
    )
    return _a_salida_detalle(detalle)


@router.post(
    "/{conteo_id}/cerrar",
    response_model=ConteoSalida,
    summary="Cerrar un conteo: genera los movimientos de ajuste",
)
def cerrar(
    conteo_id: int,
    datos: ConteoCerrar = ConteoCerrar(),
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(administrador_o_almacen),
) -> ConteoSalida:
    """La regla de negocio vive en app/services/conteos.py::cerrar_conteo."""
    conteo = cerrar_conteo(
        db, conteo_id=conteo_id, usuario_id=usuario.id, cerrado_en=datos.cerrado_en
    )
    return _a_salida(conteo)
