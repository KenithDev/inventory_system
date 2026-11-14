"""Núcleo del pipeline ML: un grafo dirigido acíclico de nodos.  RF08.

Cada etapa (extraer ventas, construir features, entrenar LightGBM, ...) es un
`Nodo` con sus dependencias explícitas. `Pipeline` los ordena topológicamente,
los ejecuta compartiendo un `Contexto` y deja, por nodo, su estado, cuánto tardó
y un resumen con sus cifras. Ese rastro es lo que se guarda en `ejecuciones_ml`
y lo que muestra el módulo de Machine Learning del frontend.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

PENDIENTE = "PENDIENTE"
EXITO = "EXITO"
OMITIDO = "OMITIDO"
ERROR = "ERROR"


class PipelineOmitido(Exception):  # noqa: N818 — no es un error: faltan datos
    """Detiene el pipeline sin considerarlo un fallo (p. ej. historia insuficiente)."""


@dataclass
class Contexto:
    db: Session
    parametros: dict[str, Any]
    #: Lo que cada nodo produce para los siguientes (DataFrames, modelos, ...).
    datos: dict[str, Any] = field(default_factory=dict)
    resultados: list[dict[str, Any]] = field(default_factory=list)
    estado: str = PENDIENTE
    motivo: str | None = None
    excepcion: BaseException | None = None

    @property
    def exito(self) -> bool:
        return self.estado == EXITO


@dataclass(frozen=True)
class Nodo:
    nombre: str
    descripcion: str
    #: Recibe el contexto y devuelve un resumen JSON-serializable (o `None`).
    funcion: Callable[[Contexto], dict[str, Any] | None]
    depende_de: tuple[str, ...] = ()


class Pipeline:
    def __init__(self, nombre: str, nodos: list[Nodo]):
        self.nombre = nombre
        self.nodos = self._orden_topologico(nodos)

    @staticmethod
    def _orden_topologico(nodos: list[Nodo]) -> list[Nodo]:
        """Kahn: respeta las dependencias y, entre nodos libres, el orden declarado."""
        por_nombre = {n.nombre: n for n in nodos}
        if len(por_nombre) != len(nodos):
            raise ValueError("Hay nodos con el mismo nombre en el pipeline.")
        for nodo in nodos:
            faltantes = set(nodo.depende_de) - por_nombre.keys()
            if faltantes:
                raise ValueError(
                    f"El nodo '{nodo.nombre}' depende de nodos inexistentes: {faltantes}"
                )

        pendientes = {n.nombre: set(n.depende_de) for n in nodos}
        orden: list[Nodo] = []
        while pendientes:
            libres = [n for n in nodos if n.nombre in pendientes and not pendientes[n.nombre]]
            if not libres:
                raise ValueError(f"El pipeline tiene un ciclo entre: {sorted(pendientes)}")
            for nodo in libres:
                orden.append(nodo)
                del pendientes[nodo.nombre]
                for deps in pendientes.values():
                    deps.discard(nodo.nombre)
        return orden

    def grafo(self) -> list[dict[str, Any]]:
        """Estructura del grafo, sin ejecutar nada (para documentarlo o dibujarlo)."""
        return [
            {"nombre": n.nombre, "descripcion": n.descripcion, "depende_de": list(n.depende_de)}
            for n in self.nodos
        ]

    def correr(self, db: Session, *, capturar: bool = False, **parametros: Any) -> Contexto:
        """Ejecuta los nodos en orden. Un nodo que falla u omite detiene el resto.

        Con `capturar=False` la excepción de un nodo se vuelve a lanzar tras
        dejar registrado su estado; con `True` queda solo en el contexto.
        """
        contexto = Contexto(db=db, parametros=parametros)
        contexto.resultados = [
            {
                "nombre": n.nombre, "descripcion": n.descripcion, "depende_de": list(n.depende_de),
                "estado": PENDIENTE, "duracion_ms": None, "resumen": None, "error": None,
            }
            for n in self.nodos
        ]

        for nodo, resultado in zip(self.nodos, contexto.resultados, strict=True):
            inicio = time.perf_counter()
            try:
                resultado["resumen"] = nodo.funcion(contexto)
                resultado["estado"] = EXITO
            except PipelineOmitido as exc:
                resultado["estado"] = OMITIDO
                resultado["error"] = str(exc)
                contexto.estado, contexto.motivo = OMITIDO, str(exc)
                logger.warning("Pipeline %s omitido en '%s': %s", self.nombre, nodo.nombre, exc)
            except Exception as exc:
                resultado["estado"] = ERROR
                resultado["error"] = f"{type(exc).__name__}: {exc}"[:500]
                contexto.estado, contexto.motivo = ERROR, resultado["error"]
                contexto.excepcion = exc
                logger.exception("Pipeline %s falló en el nodo '%s'.", self.nombre, nodo.nombre)
            finally:
                resultado["duracion_ms"] = round((time.perf_counter() - inicio) * 1000)

            if resultado["estado"] != EXITO:
                if contexto.excepcion is not None and not capturar:
                    raise contexto.excepcion
                return contexto

        contexto.estado = EXITO
        return contexto
