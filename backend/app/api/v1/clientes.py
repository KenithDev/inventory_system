"""Registro y administración de clientes.

Antes de esto, un cliente solo podía darse de alta como efecto colateral de
registrar una venta (ver `app/services/ventas.py`), o consultarse de solo
lectura desde `GET /despachos/clientes`. Este módulo añade el CRUD completo
para poder registrar y mantener clientes fuera del flujo de venta —por
ejemplo, al crear un pedido en Despachos.
"""
from __future__ import annotations

import re

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.consultas import obtener_o_404
from app.core.database import get_db
from app.core.deps import cualquier_rol, solo_administrador
from app.core.paginacion import Pagina, ParametrosPagina, paginar
from app.models import Cliente

router = APIRouter(prefix="/clientes", tags=["Clientes"])

#: El campo se llama `ruc` mas admite también DNI: 8 dígitos para persona
#: natural, 11 para persona jurídica — el mismo criterio que ya valida
#: RegistrarVenta.tsx al crear un cliente al vuelo desde una boleta/factura.
PATRON_DOCUMENTO = re.compile(r"^\d{8}(\d{3})?$")


class ClienteSalida(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    ruc: str
    razon_social: str
    direccion: str | None
    canal: str | None
    activo: bool


class ClienteCrear(BaseModel):
    ruc: str = Field(min_length=8, max_length=11)
    razon_social: str = Field(min_length=1, max_length=140)
    direccion: str | None = None
    canal: str | None = Field(default=None, max_length=30)

    @field_validator("ruc")
    @classmethod
    def documento_valido(cls, v: str) -> str:
        limpio = v.strip()
        if not PATRON_DOCUMENTO.fullmatch(limpio):
            raise ValueError("Debe ser un DNI (8 dígitos) o un RUC (11 dígitos).")
        return limpio

    @field_validator("razon_social")
    @classmethod
    def sin_espacios_alrededor(cls, v: str) -> str:
        limpio = v.strip()
        if not limpio:
            raise ValueError("No puede estar vacío.")
        return limpio


class ClienteActualizar(BaseModel):
    """Todos los campos son opcionales: es una actualización parcial."""

    ruc: str | None = Field(default=None, min_length=8, max_length=11)
    razon_social: str | None = Field(default=None, min_length=1, max_length=140)
    direccion: str | None = None
    canal: str | None = Field(default=None, max_length=30)
    activo: bool | None = None

    @field_validator("ruc")
    @classmethod
    def documento_valido(cls, v: str | None) -> str | None:
        if v is None:
            return v
        limpio = v.strip()
        if not PATRON_DOCUMENTO.fullmatch(limpio):
            raise ValueError("Debe ser un DNI (8 dígitos) o un RUC (11 dígitos).")
        return limpio

    @field_validator("razon_social")
    @classmethod
    def sin_espacios_alrededor(cls, v: str | None) -> str | None:
        if v is None:
            return v
        limpio = v.strip()
        if not limpio:
            raise ValueError("No puede estar vacío.")
        return limpio


def _rechazar_documento_duplicado(db: Session, ruc: str) -> None:
    if db.scalar(select(Cliente).where(Cliente.ruc == ruc)) is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Ya existe un cliente con el documento '{ruc}'.",
        )


def _obtener_cliente(db: Session, cliente_id: int) -> Cliente:
    return obtener_o_404(db, Cliente, cliente_id, "el cliente")


@router.get("", response_model=Pagina[ClienteSalida], summary="Listar clientes")
def listar(
    db: Session = Depends(get_db),
    _=Depends(cualquier_rol),
    parametros: ParametrosPagina = Depends(),
    texto: str | None = Query(None, description="Busca en el documento y en la razón social"),
    activo: bool | None = Query(True, description="null devuelve activos e inactivos"),
) -> Pagina[ClienteSalida]:
    condiciones = []
    if activo is not None:
        condiciones.append(Cliente.activo == activo)
    if texto and texto.strip():
        patron = f"%{texto.strip()}%"
        condiciones.append(
            or_(Cliente.ruc.ilike(patron), Cliente.razon_social.ilike(patron))
        )

    return paginar(
        db, Cliente, parametros,
        condiciones=condiciones,
        consulta_items=select(Cliente).order_by(Cliente.razon_social),
    )


@router.get("/{cliente_id}", response_model=ClienteSalida, summary="Ver un cliente")
def ver(
    cliente_id: int, db: Session = Depends(get_db), _=Depends(cualquier_rol)
) -> Cliente:
    return _obtener_cliente(db, cliente_id)


@router.post(
    "", response_model=ClienteSalida, status_code=status.HTTP_201_CREATED,
    summary="Registrar un cliente",
)
def crear(
    datos: ClienteCrear, db: Session = Depends(get_db), _=Depends(solo_administrador)
) -> Cliente:
    _rechazar_documento_duplicado(db, datos.ruc)

    cliente = Cliente(**datos.model_dump(), activo=True)
    db.add(cliente)
    db.commit()
    db.refresh(cliente)
    return cliente


@router.patch("/{cliente_id}", response_model=ClienteSalida, summary="Editar un cliente")
def actualizar(
    cliente_id: int,
    datos: ClienteActualizar,
    db: Session = Depends(get_db),
    _=Depends(solo_administrador),
) -> Cliente:
    cliente = _obtener_cliente(db, cliente_id)
    cambios = datos.model_dump(exclude_unset=True)

    if not cambios:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="No se envió ningún campo para actualizar.",
        )

    if "ruc" in cambios and cambios["ruc"] != cliente.ruc:
        _rechazar_documento_duplicado(db, cambios["ruc"])

    for campo, valor in cambios.items():
        setattr(cliente, campo, valor)

    db.commit()
    db.refresh(cliente)
    return cliente


@router.delete("/{cliente_id}", response_model=ClienteSalida, summary="Desactivar un cliente")
def desactivar(
    cliente_id: int, db: Session = Depends(get_db), _=Depends(solo_administrador)
) -> Cliente:
    """Borrado LÓGICO: marca el cliente como inactivo, no lo elimina."""
    cliente = _obtener_cliente(db, cliente_id)
    cliente.activo = False
    db.commit()
    db.refresh(cliente)
    return cliente
