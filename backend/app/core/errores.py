"""Vocabulario de errores de dominio y su traducción a HTTP."""
from __future__ import annotations

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError


class ErrorDominio(Exception):
    """Base de los errores de negocio; `detalle` es el mensaje para el usuario."""

    def __init__(self, detalle: str) -> None:
        self.detalle = detalle
        super().__init__(detalle)


class NoEncontrado(ErrorDominio):
    """El recurso pedido no existe."""


class ReferenciaInvalida(ErrorDominio):
    """Una clave foránea de la petición no existe."""


class RecursoEnUso(ErrorDominio):
    """No se puede borrar: hay registros que dependen de este recurso."""


class CodigoDuplicado(ErrorDominio):
    """Ya existe un recurso con ese código/nombre único."""


class ConflictoEstado(ErrorDominio):
    """La operación no es válida en el estado actual de la entidad."""


class StockInsuficiente(ErrorDominio):
    """La salida solicitada supera la existencia disponible."""


class DuplicadoConcurrente(ErrorDominio):
    """El mismo recurso ya fue registrado (carrera de idempotencia)."""


class ErrorInterno(ErrorDominio):
    """Falla que no puede corregir quien hace la petición (p.ej. datos."""


_STATUS_POR_ERROR: dict[type[ErrorDominio], int] = {
    NoEncontrado: status.HTTP_404_NOT_FOUND,
    ReferenciaInvalida: status.HTTP_422_UNPROCESSABLE_ENTITY,
    RecursoEnUso: status.HTTP_409_CONFLICT,
    CodigoDuplicado: status.HTTP_409_CONFLICT,
    ConflictoEstado: status.HTTP_409_CONFLICT,
    StockInsuficiente: status.HTTP_422_UNPROCESSABLE_ENTITY,
    DuplicadoConcurrente: status.HTTP_409_CONFLICT,
    ErrorInterno: status.HTTP_500_INTERNAL_SERVER_ERROR,
}


_STATUS_POR_DEFECTO = status.HTTP_400_BAD_REQUEST


def _manejar_error_dominio(request: Request, exc: ErrorDominio) -> JSONResponse:
    status_code = _STATUS_POR_DEFECTO
    for clase in type(exc).__mro__:
        if clase in _STATUS_POR_ERROR:
            status_code = _STATUS_POR_ERROR[clase]
            break
    return JSONResponse(status_code=status_code, content={"detail": exc.detalle})


def registrar_manejadores_errores(app: FastAPI) -> None:
    """Registra el manejador sobre la clase base `ErrorDominio`."""
    app.add_exception_handler(ErrorDominio, _manejar_error_dominio)


def interpretar_error_integridad(exc: IntegrityError) -> ErrorDominio:
    """Traduce un `IntegrityError` de la base a un error de dominio tipado."""
    mensaje = str(exc.orig)
    if "uuid_operacion" in mensaje:
        return DuplicadoConcurrente("El movimiento ya estaba registrado. No se duplicó.")
    if "unidades sueltas" in mensaje:
        return StockInsuficiente(
            "No hay suficientes unidades sueltas: abre una caja del lote primero."
        )
    if "Stock insuficiente" in mensaje:
        return StockInsuficiente(
            "Stock insuficiente: la cantidad a descontar supera la existencia "
            "disponible en esa ubicación."
        )
    return ErrorDominio(f"No se pudo completar la operación: {exc.orig}")
