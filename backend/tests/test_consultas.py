"""Pruebas de app/core/consultas.py.

Usa Familia/Especie/Producto (ya definidos en app/models/maestros.py) como
modelos de prueba: dan de gratis una FK real (Producto.familia_id) y una
columna única (Familia.codigo) sin tener que declarar modelos ad-hoc.
"""
from decimal import Decimal

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.consultas import (
    asegurar_estado,
    asegurar_existe,
    obtener_o_404,
    rechazar_codigo_duplicado,
    rechazar_si_en_uso,
)
from app.core.errores import (
    CodigoDuplicado,
    ConflictoEstado,
    NoEncontrado,
    RecursoEnUso,
    ReferenciaInvalida,
)
from app.models import Base, Especie, Familia, Producto, UnidadMedida

TABLAS = [Familia.__table__, Especie.__table__, UnidadMedida.__table__, Producto.__table__]


@pytest.fixture
def sesion():
    motor = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    Base.metadata.create_all(motor, tables=TABLAS)
    Sesion = sessionmaker(bind=motor, autoflush=False)
    db = Sesion()
    try:
        yield db
    finally:
        db.close()
        Base.metadata.drop_all(motor, tables=TABLAS)


@pytest.fixture
def familia(sesion):
    f = Familia(codigo="FIL", nombre="FILETE")
    sesion.add(f)
    sesion.commit()
    return f


# ═══════════════════════ obtener_o_404 ═══════════════════════

def test_obtener_o_404_devuelve_la_fila_si_existe(sesion, familia):
    assert obtener_o_404(sesion, Familia, familia.id, "la familia") is familia


def test_obtener_o_404_lanza_no_encontrado(sesion):
    with pytest.raises(NoEncontrado) as exc_info:
        obtener_o_404(sesion, Familia, 9999, "la familia")
    assert exc_info.value.detalle == "No existe la familia con id 9999."


def test_obtener_o_404_acepta_una_consulta_ya_armada(sesion, familia):
    from sqlalchemy import select

    consulta = select(Familia).where(Familia.nombre == "FILETE")
    assert obtener_o_404(sesion, Familia, familia.id, "la familia", consulta=consulta) is familia


# ═══════════════════════ asegurar_existe ═══════════════════════

def test_asegurar_existe_no_lanza_si_existe(sesion, familia):
    asegurar_existe(sesion, Familia, familia.id, "la familia")  # no debe lanzar


def test_asegurar_existe_lanza_referencia_invalida(sesion):
    with pytest.raises(ReferenciaInvalida) as exc_info:
        asegurar_existe(sesion, Familia, 9999, "la familia")
    assert exc_info.value.detalle == "No existe la familia con id 9999."


# ═══════════════════════ rechazar_si_en_uso ═══════════════════════

def test_rechazar_si_en_uso_no_lanza_sin_referencias(sesion, familia):
    rechazar_si_en_uso(sesion, Producto, Producto.familia_id, familia.id, "la familia")


def test_rechazar_si_en_uso_lanza_recurso_en_uso(sesion, familia):
    especie = Especie(codigo="CAB", nombre="Caballa")
    unidad = UnidadMedida(nombre="Caja", abreviatura="CJA")
    sesion.add_all([especie, unidad])
    sesion.flush()
    sesion.add(Producto(
        codigo_sku="SKU-001", nombre="Filete de caballa",
        familia_id=familia.id, especie_id=especie.id, unidad_id=unidad.id,
        stock_minimo=Decimal("10"), stock_maximo=Decimal("100"),
        lead_time_dias=14, nivel_servicio=Decimal("0.95"), activo=True,
    ))
    sesion.commit()

    with pytest.raises(RecursoEnUso) as exc_info:
        rechazar_si_en_uso(sesion, Producto, Producto.familia_id, familia.id, "la familia 'FILETE'")
    assert "1 registro asociado" in exc_info.value.detalle


# ═══════════════════════ rechazar_codigo_duplicado ═══════════════════════

def test_rechazar_codigo_duplicado_no_lanza_si_es_libre(sesion, familia):
    rechazar_codigo_duplicado(sesion, Familia, Familia.codigo, "GRA", "una familia")


def test_rechazar_codigo_duplicado_lanza_codigo_duplicado(sesion, familia):
    with pytest.raises(CodigoDuplicado) as exc_info:
        rechazar_codigo_duplicado(sesion, Familia, Familia.codigo, "FIL", "una familia")
    assert "FIL" in exc_info.value.detalle


# ═══════════════════════ asegurar_estado ═══════════════════════

def test_asegurar_estado_no_lanza_si_coincide():
    from types import SimpleNamespace

    entidad = SimpleNamespace(estado="PENDIENTE")
    asegurar_estado(entidad, "estado", "PENDIENTE", "El pedido 5")


def test_asegurar_estado_lanza_conflicto_estado():
    from types import SimpleNamespace

    entidad = SimpleNamespace(estado="DESPACHADO")
    with pytest.raises(ConflictoEstado) as exc_info:
        asegurar_estado(entidad, "estado", "PENDIENTE", "El pedido 5")
    assert exc_info.value.detalle == "El pedido 5 ya está en estado 'DESPACHADO'."


def test_asegurar_estado_admite_un_sufijo_de_mensaje():
    from types import SimpleNamespace

    entidad = SimpleNamespace(estado="DESPACHADO")
    with pytest.raises(ConflictoEstado) as exc_info:
        asegurar_estado(
            entidad, "estado", "PENDIENTE", "El pedido 5", sufijo="y no admite cambios"
        )
    esperado = "El pedido 5 ya está en estado 'DESPACHADO' y no admite cambios."
    assert exc_info.value.detalle == esperado
