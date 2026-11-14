"""Pruebas de app/core/errores.py.

Verifica que cada tipo de ErrorDominio se traduce al status HTTP correcto
cuando se lanza dentro de un endpoint, y que interpretar_error_integridad
clasifica los mensajes de IntegrityError que hoy interpretan a mano
movimientos.py y sync.py.
"""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError

from app.core.errores import (
    CodigoDuplicado,
    ConflictoEstado,
    DuplicadoConcurrente,
    ErrorDominio,
    ErrorInterno,
    NoEncontrado,
    RecursoEnUso,
    ReferenciaInvalida,
    StockInsuficiente,
    interpretar_error_integridad,
    registrar_manejadores_errores,
)


@pytest.fixture
def cliente():
    """App mínima con un endpoint por cada tipo de error, para probar la
    traducción a HTTP sin depender de ningún router real."""
    app = FastAPI()
    registrar_manejadores_errores(app)

    tipos = {
        "no-encontrado": NoEncontrado,
        "referencia-invalida": ReferenciaInvalida,
        "recurso-en-uso": RecursoEnUso,
        "codigo-duplicado": CodigoDuplicado,
        "conflicto-estado": ConflictoEstado,
        "stock-insuficiente": StockInsuficiente,
        "duplicado-concurrente": DuplicadoConcurrente,
        "error-interno": ErrorInterno,
        "generico": ErrorDominio,
    }
    for ruta, tipo in tipos.items():
        def endpoint(tipo=tipo):
            raise tipo("mensaje de prueba")
        app.add_api_route(f"/{ruta}", endpoint, methods=["GET"])

    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize(
    ("ruta", "status_esperado"),
    [
        ("no-encontrado", 404),
        ("referencia-invalida", 422),
        ("recurso-en-uso", 409),
        ("codigo-duplicado", 409),
        ("conflicto-estado", 409),
        ("stock-insuficiente", 422),
        ("duplicado-concurrente", 409),
        ("error-interno", 500),
        ("generico", 400),  # fallback: ErrorDominio base sin subtipo registrado
    ],
)
def test_cada_error_de_dominio_se_traduce_al_status_correcto(cliente, ruta, status_esperado):
    r = cliente.get(f"/{ruta}")
    assert r.status_code == status_esperado
    assert r.json() == {"detail": "mensaje de prueba"}


def test_una_subclase_no_registrada_hereda_el_status_de_su_padre():
    """Starlette resuelve el manejador recorriendo el MRO: una subclase nueva
    de una ya registrada no necesita tocar este archivo."""

    class NoEncontradoEspecifico(NoEncontrado):
        pass

    app = FastAPI()
    registrar_manejadores_errores(app)

    def endpoint():
        raise NoEncontradoEspecifico("no está")

    app.add_api_route("/especifico", endpoint, methods=["GET"])
    r = TestClient(app, raise_server_exceptions=False).get("/especifico")
    assert r.status_code == 404


# ═══════════════════ interpretar_error_integridad ═══════════════════

def _integrity_error(mensaje_original: str) -> IntegrityError:
    return IntegrityError("statement", {}, Exception(mensaje_original))


def test_uuid_operacion_duplicado_se_interpreta_como_duplicado_concurrente():
    exc = _integrity_error(
        'duplicate key value violates unique constraint "uq_mov_uuid_operacion"'
    )
    error = interpretar_error_integridad(exc)
    assert isinstance(error, DuplicadoConcurrente)
    assert "ya estaba registrado" in error.detalle


def test_stock_insuficiente_se_interpreta_como_tal():
    exc = _integrity_error("ERROR: Stock insuficiente para el producto 5")
    error = interpretar_error_integridad(exc)
    assert isinstance(error, StockInsuficiente)
    assert "Stock insuficiente" in error.detalle


def test_error_de_integridad_desconocido_cae_al_generico():
    exc = _integrity_error("violación de restricción no reconocida")
    error = interpretar_error_integridad(exc)
    assert type(error) is ErrorDominio
    assert "No se pudo completar la operación" in error.detalle
