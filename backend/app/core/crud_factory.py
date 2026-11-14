"""Fábrica de endpoints CRUD para catálogos maestros.

NO añadir `from __future__ import annotations`: los endpoints se generan
con los esquemas como anotaciones del closure y, diferidas, FastAPI no
las resuelve y trata el cuerpo como parámetro de query.
"""
from collections.abc import Sequence
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.consultas import (
    asegurar_existe,
    obtener_o_404,
    rechazar_codigo_duplicado,
    rechazar_si_en_uso,
)
from app.core.database import get_db
from app.core.deps import cualquier_rol, solo_administrador


def registrar_crud_simple(
    router: APIRouter,
    *,
    prefix: str,
    modelo: Any,
    esquema_salida: type[BaseModel],
    esquema_entrada: type[BaseModel],
    etiqueta: str,
    orden_por: Any = None,
    campo_unico: str | None = None,
    incluir_crear: bool = True,
    incluir_actualizar: bool = True,
    incluir_eliminar: bool = True,
    validar_fk: Sequence[tuple[str, Any, str]] = (),
    en_uso_por: Sequence[tuple[Any, Any]] = (),
) -> None:
    """Registra en `router` los endpoints de un catálogo simple (una tabla,."""
    ruta_id = f"{prefix}/{{id_}}"
    nombre_ruta = prefix.strip("/")
    columna_orden = orden_por if orden_por is not None else modelo.id

    def _validar_referencias(db: Session, datos: BaseModel) -> None:
        for campo, modelo_fk, etiqueta_fk in validar_fk:
            valor = getattr(datos, campo)
            if valor is None:
                continue
            asegurar_existe(db, modelo_fk, valor, etiqueta_fk)

    @router.get(
        prefix,
        response_model=list[esquema_salida],
        summary=f"Listar {nombre_ruta}",
        operation_id=f"listar_{nombre_ruta}",
    )
    def listar(db: Session = Depends(get_db), _=Depends(cualquier_rol)):
        return db.scalars(select(modelo).order_by(columna_orden)).all()

    if incluir_crear:

        @router.post(
            prefix,
            response_model=esquema_salida,
            status_code=201,
            summary=f"Crear {etiqueta}",
            operation_id=f"crear_{nombre_ruta}",
        )
        def crear(
            datos: esquema_entrada,
            db: Session = Depends(get_db),
            _=Depends(solo_administrador),
        ):
            _validar_referencias(db, datos)
            if campo_unico is not None:
                columna = getattr(modelo, campo_unico)
                valor = getattr(datos, campo_unico)
                rechazar_codigo_duplicado(db, modelo, columna, valor, etiqueta)
            fila = modelo(**datos.model_dump())
            db.add(fila)
            db.commit()
            db.refresh(fila)
            return fila

    if incluir_actualizar:

        @router.patch(
            ruta_id,
            response_model=esquema_salida,
            summary=f"Editar {etiqueta}",
            operation_id=f"actualizar_{nombre_ruta}",
        )
        def actualizar(
            id_: int,
            datos: esquema_entrada,
            db: Session = Depends(get_db),
            _=Depends(solo_administrador),
        ):
            fila = obtener_o_404(db, modelo, id_, etiqueta)
            _validar_referencias(db, datos)
            if campo_unico is not None:
                nuevo_valor = getattr(datos, campo_unico)
                if nuevo_valor != getattr(fila, campo_unico):
                    columna = getattr(modelo, campo_unico)
                    rechazar_codigo_duplicado(db, modelo, columna, nuevo_valor, etiqueta)
            for campo, valor in datos.model_dump().items():
                setattr(fila, campo, valor)
            db.commit()
            db.refresh(fila)
            return fila

    if incluir_eliminar:

        @router.delete(
            ruta_id,
            status_code=204,
            summary=f"Eliminar {etiqueta}",
            operation_id=f"eliminar_{nombre_ruta}",
        )
        def eliminar(id_: int, db: Session = Depends(get_db), _=Depends(solo_administrador)):
            fila = obtener_o_404(db, modelo, id_, etiqueta)
            for modelo_hijo, columna in en_uso_por:
                rechazar_si_en_uso(db, modelo_hijo, columna, id_, etiqueta)
            db.delete(fila)
            db.commit()
