"""Activos fijos de la fábrica (equipos, maquinaria, vehículos)."""
from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, Body, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.consultas import asegurar_existe, obtener_o_404, rechazar_codigo_duplicado
from app.core.database import get_db
from app.core.deps import administrador_o_almacen, solo_administrador
from app.core.errores import ErrorDominio
from app.models import Activo, Almacen, Usuario

router = APIRouter(prefix="/activos", tags=["Activos"])

Categoria = Literal["COMPUTO", "MAQUINARIA", "VEHICULO", "OTRO"]
Estado = Literal["OPERATIVO", "EN_REPARACION", "BAJA"]


class ActivoSalida(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    codigo_interno: str
    nombre: str
    categoria: Categoria
    marca: str | None
    modelo: str | None
    numero_serie: str | None
    anio_compra: int | None
    anio_fabricacion: int | None
    almacen_id: int | None
    responsable_usuario_id: int | None
    estado: Estado
    valor_compra: Decimal | None
    fecha_compra: date | None
    observacion: str | None
    activo: bool


class ActivoEntrada(BaseModel):
    """Formulario completo: lo usa administrador."""

    codigo_interno: str = Field(min_length=1, max_length=30)
    nombre: str = Field(min_length=1, max_length=140)
    categoria: Categoria
    marca: str | None = Field(default=None, max_length=60)
    modelo: str | None = Field(default=None, max_length=60)
    numero_serie: str = Field(min_length=1, max_length=80)
    anio_compra: int | None = Field(default=None, ge=1900, le=2100)
    anio_fabricacion: int | None = Field(default=None, ge=1900, le=2100)
    almacen_id: int | None = None
    responsable_usuario_id: int | None = None
    estado: Estado = "OPERATIVO"
    valor_compra: Decimal | None = Field(default=None, ge=0)
    fecha_compra: date | None = None
    observacion: str | None = None
    activo: bool = True


class ActivoActualizar(BaseModel):
    """Todos los campos son opcionales: es una actualización parcial."""

    codigo_interno: str | None = Field(default=None, min_length=1, max_length=30)
    nombre: str | None = Field(default=None, min_length=1, max_length=140)
    categoria: Categoria | None = None
    marca: str | None = Field(default=None, max_length=60)
    modelo: str | None = Field(default=None, max_length=60)
    numero_serie: str | None = Field(default=None, min_length=1, max_length=80)
    anio_compra: int | None = Field(default=None, ge=1900, le=2100)
    anio_fabricacion: int | None = Field(default=None, ge=1900, le=2100)
    almacen_id: int | None = None
    responsable_usuario_id: int | None = None
    estado: Estado | None = None
    valor_compra: Decimal | None = Field(default=None, ge=0)
    fecha_compra: date | None = None
    observacion: str | None = None
    activo: bool | None = None


class ActivoAlmacenEntrada(BaseModel):
    """Formulario reducido: lo usa almacén para registrar sus propios equipos.

    `extra="forbid"` para que un usuario almacén no pueda colarse campos de
    administrador (categoría, almacén, responsable, valor de compra, etc.)
    en el cuerpo de la petición.
    """

    model_config = ConfigDict(extra="forbid")

    nombre: str = Field(min_length=1, max_length=140)
    marca: str | None = Field(default=None, max_length=60)
    numero_serie: str = Field(min_length=1, max_length=80)
    anio_compra: int | None = Field(default=None, ge=1900, le=2100)
    anio_fabricacion: int | None = Field(default=None, ge=1900, le=2100)


def _generar_codigo_interno(db: Session) -> str:
    """Código único autogenerado para los equipos que registra almacén."""
    for _ in range(5):
        candidato = f"EQ-{uuid.uuid4().hex[:8].upper()}"
        if db.scalar(select(Activo).where(Activo.codigo_interno == candidato)) is None:
            return candidato
    raise ErrorDominio("No se pudo generar un código interno único. Intenta de nuevo.")


def _obtener_activo(db: Session, activo_id: int) -> Activo:
    return obtener_o_404(db, Activo, activo_id, "el activo")


def _error_422(exc: ValidationError) -> HTTPException:
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=exc.errors())


@router.get("", response_model=list[ActivoSalida], summary="Listar activos")
def listar(db: Session = Depends(get_db), _=Depends(administrador_o_almacen)) -> list[Activo]:
    return db.scalars(select(Activo).order_by(Activo.id)).all()


@router.get("/{activo_id}", response_model=ActivoSalida, summary="Ver un activo")
def ver(
    activo_id: int,
    db: Session = Depends(get_db),
    _=Depends(administrador_o_almacen),
) -> Activo:
    return _obtener_activo(db, activo_id)


@router.post(
    "",
    response_model=ActivoSalida,
    status_code=status.HTTP_201_CREATED,
    summary="Registrar un activo",
)
def crear(
    datos: dict[str, Any] = Body(...),
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(administrador_o_almacen),
) -> Activo:
    """Administrador envía el formulario completo; almacén solo registra su
    propio equipo con los datos básicos y el resto se completa solo."""
    if usuario.rol.nombre == "almacen":
        try:
            entrada = ActivoAlmacenEntrada(**datos)
        except ValidationError as exc:
            raise _error_422(exc) from exc

        rechazar_codigo_duplicado(
            db, Activo, Activo.numero_serie, entrada.numero_serie,
            "un equipo con ese número de serie",
        )
        activo = Activo(
            codigo_interno=_generar_codigo_interno(db),
            nombre=entrada.nombre,
            categoria="OTRO",
            marca=entrada.marca,
            numero_serie=entrada.numero_serie,
            anio_compra=entrada.anio_compra,
            anio_fabricacion=entrada.anio_fabricacion,
            responsable_usuario_id=usuario.id,
        )
    else:
        try:
            entrada = ActivoEntrada(**datos)
        except ValidationError as exc:
            raise _error_422(exc) from exc

        rechazar_codigo_duplicado(
            db, Activo, Activo.codigo_interno, entrada.codigo_interno, "el activo"
        )
        if entrada.almacen_id is not None:
            asegurar_existe(db, Almacen, entrada.almacen_id, "el almacén")
        if entrada.responsable_usuario_id is not None:
            asegurar_existe(db, Usuario, entrada.responsable_usuario_id, "el usuario responsable")
        activo = Activo(**entrada.model_dump())

    db.add(activo)
    db.commit()
    db.refresh(activo)
    return activo


@router.patch("/{activo_id}", response_model=ActivoSalida, summary="Editar un activo")
def actualizar(
    activo_id: int,
    datos: ActivoActualizar,
    db: Session = Depends(get_db),
    _=Depends(solo_administrador),
) -> Activo:
    activo = _obtener_activo(db, activo_id)
    cambios = datos.model_dump(exclude_unset=True)

    if not cambios:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="No se envió ningún campo para actualizar.",
        )

    if "codigo_interno" in cambios and cambios["codigo_interno"] != activo.codigo_interno:
        rechazar_codigo_duplicado(
            db, Activo, Activo.codigo_interno, cambios["codigo_interno"], "el activo"
        )
    if "almacen_id" in cambios and cambios["almacen_id"] is not None:
        asegurar_existe(db, Almacen, cambios["almacen_id"], "el almacén")
    if "responsable_usuario_id" in cambios and cambios["responsable_usuario_id"] is not None:
        asegurar_existe(db, Usuario, cambios["responsable_usuario_id"], "el usuario responsable")

    for campo, valor in cambios.items():
        setattr(activo, campo, valor)

    db.commit()
    db.refresh(activo)
    return activo


@router.delete("/{activo_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Eliminar un activo")
def eliminar(activo_id: int, db: Session = Depends(get_db), _=Depends(solo_administrador)):
    activo = _obtener_activo(db, activo_id)
    db.delete(activo)
    db.commit()
