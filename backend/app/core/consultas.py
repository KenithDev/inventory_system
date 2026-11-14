"""Ayudantes genéricos de consulta y de validación de negocio."""
from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session
from sqlalchemy.sql import Select

from app.core.errores import (
    CodigoDuplicado,
    ConflictoEstado,
    NoEncontrado,
    RecursoEnUso,
    ReferenciaInvalida,
)


def obtener_o_404(db: Session, modelo, id_: int, etiqueta: str, *, consulta: Select | None = None):
    """Busca `modelo` por clave primaria; lanza NoEncontrado si no existe."""
    stmt = consulta if consulta is not None else select(modelo)
    fila = db.scalar(stmt.where(modelo.id == id_))
    if fila is None:
        raise NoEncontrado(f"No existe {etiqueta} con id {id_}.")
    return fila


def asegurar_existe(db: Session, modelo, id_: int, etiqueta: str) -> None:
    """Comprueba que exista una fila con esa clave primaria, sin necesitarla."""
    if db.scalar(select(modelo.id).where(modelo.id == id_)) is None:
        raise ReferenciaInvalida(f"No existe {etiqueta} con id {id_}.")


def rechazar_si_en_uso(db: Session, modelo_hijo, columna, id_: int, etiqueta: str) -> None:
    """Impide una operación (normalmente un borrado) sobre un maestro que ya."""
    usos = db.scalar(select(func.count()).select_from(modelo_hijo).where(columna == id_)) or 0
    if usos:
        raise RecursoEnUso(
            f"No se puede eliminar {etiqueta}: tiene {usos} "
            f"{'registro asociado' if usos == 1 else 'registros asociados'}. "
            "Reasígnalos antes de borrarla."
        )


def rechazar_codigo_duplicado(db: Session, modelo, columna, valor: Any, etiqueta: str) -> None:
    """Impide crear o editar un recurso con un código/nombre que ya existe."""
    if db.scalar(select(modelo).where(columna == valor)) is not None:
        raise CodigoDuplicado(f"Ya existe {etiqueta} con el código '{valor}'.")


def asegurar_estado(entidad, campo: str, esperado: str, etiqueta: str, *, sufijo: str = "") -> None:
    """Guarda de transición: exige que `getattr(entidad, campo) == esperado`."""
    actual = getattr(entidad, campo)
    if actual != esperado:
        detalle = f"{etiqueta} ya está en estado '{actual}'."
        if sufijo:
            detalle = f"{etiqueta} ya está en estado '{actual}' {sufijo}."
        raise ConflictoEstado(detalle)
