"""Catálogos maestros: familias, especies, unidades y ubicaciones.  RF02."""
from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.consultas import obtener_o_404, rechazar_codigo_duplicado, rechazar_si_en_uso
from app.core.crud_factory import registrar_crud_simple
from app.core.database import get_db
from app.core.deps import cualquier_rol, solo_administrador
from app.models import (
    Almacen,
    Especie,
    Familia,
    MovimientoInventario,
    Producto,
    StockActual,
    Ubicacion,
    UnidadMedida,
)

router = APIRouter(prefix="/catalogos", tags=["Catálogos"])


class FamiliaSalida(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    codigo: str
    nombre: str


class FamiliaEntrada(BaseModel):
    codigo: str = Field(min_length=1, max_length=20)
    nombre: str = Field(min_length=1, max_length=60)


class EspecieSalida(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    codigo: str
    nombre: str
    nombre_cientifico: str | None


class EspecieEntrada(BaseModel):
    codigo: str = Field(min_length=1, max_length=10)
    nombre: str = Field(min_length=1, max_length=60)
    nombre_cientifico: str | None = Field(default=None, max_length=90)


class UnidadSalida(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    nombre: str
    abreviatura: str


class UnidadEntrada(BaseModel):
    nombre: str = Field(min_length=1, max_length=40)
    abreviatura: str = Field(min_length=1, max_length=8)


class UbicacionSalida(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    almacen_id: int
    codigo_qr: str
    zona: str | None
    pasillo: str | None
    rack: str | None
    nivel: str | None
    capacidad_max: Decimal | None


class UbicacionEntrada(BaseModel):
    almacen_id: int
    codigo_qr: str = Field(min_length=1, max_length=40)
    zona: str | None = Field(default=None, max_length=20)
    pasillo: str | None = Field(default=None, max_length=20)
    rack: str | None = Field(default=None, max_length=20)
    nivel: str | None = Field(default=None, max_length=20)
    capacidad_max: Decimal | None = Field(default=None, ge=0)


class AlmacenSalida(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    codigo: str
    nombre: str
    direccion: str | None
    tipo: str | None
    #: Ubicación interna del almacén. El cliente no gestiona ubicaciones: se
    #: crea una sola al dar de alta el local, porque el kardex y el stock la
    #: exigen. Es lo que el frontend manda al registrar un movimiento.
    ubicacion_id: int | None = None


class AlmacenEntrada(BaseModel):
    codigo: str = Field(min_length=1, max_length=15)
    nombre: str = Field(min_length=1, max_length=80)
    direccion: str | None = None
    tipo: str | None = Field(default=None, max_length=25)


registrar_crud_simple(
    router,
    prefix="/familias",
    modelo=Familia,
    esquema_salida=FamiliaSalida,
    esquema_entrada=FamiliaEntrada,
    etiqueta="una familia",
    orden_por=Familia.nombre,
    campo_unico="codigo",
    en_uso_por=[(Producto, Producto.familia_id)],
)


registrar_crud_simple(
    router,
    prefix="/especies",
    modelo=Especie,
    esquema_salida=EspecieSalida,
    esquema_entrada=EspecieEntrada,
    etiqueta="una especie",
    orden_por=Especie.nombre,
    campo_unico="codigo",
    en_uso_por=[(Producto, Producto.especie_id)],
)


registrar_crud_simple(
    router,
    prefix="/unidades",
    modelo=UnidadMedida,
    esquema_salida=UnidadSalida,
    esquema_entrada=UnidadEntrada,
    etiqueta="una unidad",
    orden_por=UnidadMedida.nombre,
    campo_unico="nombre",
    incluir_actualizar=False,
    en_uso_por=[(Producto, Producto.unidad_id)],
)


def _a_salida_almacen(db: Session, a: Almacen) -> AlmacenSalida:
    ubicacion = db.scalar(
        select(Ubicacion.id).where(Ubicacion.almacen_id == a.id).order_by(Ubicacion.id)
    )
    return AlmacenSalida(
        id=a.id, codigo=a.codigo, nombre=a.nombre, direccion=a.direccion,
        tipo=a.tipo, ubicacion_id=ubicacion,
    )


@router.get("/almacenes", response_model=list[AlmacenSalida], summary="Listar almacenes")
def listar_almacenes(db: Session = Depends(get_db), _=Depends(cualquier_rol)):
    almacenes = db.scalars(select(Almacen).order_by(Almacen.nombre)).all()
    return [_a_salida_almacen(db, a) for a in almacenes]


@router.post(
    "/almacenes", response_model=AlmacenSalida, status_code=201, summary="Crear un almacén"
)
def crear_almacen(
    datos: AlmacenEntrada, db: Session = Depends(get_db), _=Depends(solo_administrador)
):
    """Crea el local y, con él, su ubicación interna.

    El kardex y `stock_actual` exigen una ubicación, pero el cliente razona
    en locales, no en estantes: se le crea una sola y no se le muestra.
    """
    rechazar_codigo_duplicado(db, Almacen, Almacen.codigo, datos.codigo, "un almacén")

    almacen = Almacen(**datos.model_dump())
    db.add(almacen)
    db.flush()

    db.add(Ubicacion(almacen_id=almacen.id, codigo_qr=f"UB-{almacen.codigo}"))
    db.commit()
    db.refresh(almacen)
    return _a_salida_almacen(db, almacen)


@router.patch(
    "/almacenes/{id_}", response_model=AlmacenSalida, summary="Editar un almacén"
)
def actualizar_almacen(
    id_: int,
    datos: AlmacenEntrada,
    db: Session = Depends(get_db),
    _=Depends(solo_administrador),
):
    almacen = obtener_o_404(db, Almacen, id_, "un almacén")
    if datos.codigo != almacen.codigo:
        rechazar_codigo_duplicado(db, Almacen, Almacen.codigo, datos.codigo, "un almacén")
    for campo, valor in datos.model_dump().items():
        setattr(almacen, campo, valor)
    db.commit()
    db.refresh(almacen)
    return _a_salida_almacen(db, almacen)


@router.delete("/almacenes/{id_}", status_code=204, summary="Eliminar un almacén")
def eliminar_almacen(
    id_: int, db: Session = Depends(get_db), _=Depends(solo_administrador)
):
    """Solo se borra si su ubicación no tiene historial: el stock y los
    movimientos la referencian con RESTRICT."""
    almacen = obtener_o_404(db, Almacen, id_, "un almacén")

    ubicaciones = db.scalars(select(Ubicacion).where(Ubicacion.almacen_id == id_)).all()
    for u in ubicaciones:
        rechazar_si_en_uso(db, MovimientoInventario, MovimientoInventario.ubicacion_id,
                           u.id, "un almacén")
        rechazar_si_en_uso(db, StockActual, StockActual.ubicacion_id, u.id, "un almacén")
        db.delete(u)

    db.delete(almacen)
    db.commit()


registrar_crud_simple(
    router,
    prefix="/ubicaciones",
    modelo=Ubicacion,
    esquema_salida=UbicacionSalida,
    esquema_entrada=UbicacionEntrada,
    etiqueta="la ubicación",
    orden_por=Ubicacion.codigo_qr,
    campo_unico="codigo_qr",
    validar_fk=[("almacen_id", Almacen, "el almacén")],
    incluir_eliminar=False,
)
