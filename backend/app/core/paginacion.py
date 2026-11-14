"""Paginación genérica para listados."""
from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from typing import Generic, TypeVar

from fastapi import Query
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from sqlalchemy.sql import Select

T = TypeVar("T")


class ParametrosPagina:
    """Dependencia de FastAPI con los mismos límites que ya usaba cada."""

    def __init__(
        self,
        pagina: int = Query(1, ge=1, description="Número de página, empezando en 1"),
        tamano: int = Query(20, ge=1, le=100, description="Elementos por página"),
    ) -> None:
        self.pagina = pagina
        self.tamano = tamano

    @property
    def offset(self) -> int:
        return (self.pagina - 1) * self.tamano


class Pagina(BaseModel, Generic[T]):
    """Sobre de respuesta genérico para cualquier listado paginado."""

    items: list[T]
    total: int
    pagina: int
    tamano: int
    paginas: int


def paginar(
    db: Session,
    modelo,
    parametros: ParametrosPagina,
    *,
    condiciones: Sequence = (),
    consulta_items: Select | None = None,
    transformar: Callable | None = None,
) -> Pagina:
    """Ejecuta el conteo y la página de resultados, y arma el sobre `Pagina`."""
    total = db.scalar(select(func.count()).select_from(modelo).where(*condiciones)) or 0

    stmt = consulta_items if consulta_items is not None else select(modelo)
    # `unique()` es obligatorio cuando la consulta trae colecciones con
    # joinedload: el JOIN devuelve una fila por hijo y SQLAlchemy se niega a
    # entregar el resultado sin deduplicar. Sin esto, listar conteos reventaba
    # con un 500 en cuanto uno de ellos tenía detalles capturados.
    filas = (
        db.scalars(stmt.where(*condiciones).offset(parametros.offset).limit(parametros.tamano))
        .unique()
        .all()
    )
    items = [transformar(f) for f in filas] if transformar else list(filas)

    return Pagina(
        items=items,
        total=total,
        pagina=parametros.pagina,
        tamano=parametros.tamano,
        paginas=max(1, math.ceil(total / parametros.tamano)),
    )
