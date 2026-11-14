"""Pruebas de caracterización de app/api/v1/indicadores.py — RF12-14.

El router solo tiene un endpoint de lectura (serie histórica), sin
paginación. Este archivo fija su comportamiento actual (filtros por rango de
fecha y por fase, permisos) antes de tocarlo en la etapa de refactor.
"""
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import get_db
from app.core.deps import usuario_actual
from app.main import app
from app.models import Base, IndicadorSemanal

TABLAS = [IndicadorSemanal.__table__]


@pytest.fixture
def sesion():
    motor = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(motor, tables=TABLAS)
    Sesion = sessionmaker(bind=motor, autoflush=False)
    db = Sesion()
    try:
        yield db
    finally:
        db.close()
        Base.metadata.drop_all(motor, tables=TABLAS)


def usuario(rol: str):
    return SimpleNamespace(
        id=1, username=f"u_{rol}", email=f"{rol}@x.pe", nombres=rol,
        activo=True, rol=SimpleNamespace(nombre=rol),
    )


@pytest.fixture
def datos(sesion):
    """Tres semanas: dos PREPRUEBA y una POSPRUEBA, con EI/NCD variados."""
    filas = [
        IndicadorSemanal(
            anio=2025, semana_iso=1, fecha_inicio_semana=date(2025, 1, 6),
            ei=Decimal("0.9500"), ncd=Decimal("0.8000"), rm=None, dias_cobertura=None,
            fase="PREPRUEBA",
        ),
        IndicadorSemanal(
            anio=2025, semana_iso=2, fecha_inicio_semana=date(2025, 1, 13),
            ei=None, ncd=Decimal("1.0000"), rm=None, dias_cobertura=None,
            fase="PREPRUEBA",
        ),
        IndicadorSemanal(
            anio=2025, semana_iso=10, fecha_inicio_semana=date(2025, 3, 10),
            ei=Decimal("0.8800"), ncd=None, rm=None, dias_cobertura=None,
            fase="POSPRUEBA",
        ),
    ]
    sesion.add_all(filas)
    sesion.commit()
    return SimpleNamespace()


@pytest.fixture
def cliente(sesion):
    app.dependency_overrides[get_db] = lambda: sesion

    def como(rol: str = "administrador") -> TestClient:
        app.dependency_overrides[usuario_actual] = lambda: usuario(rol)
        return TestClient(app)

    yield como
    app.dependency_overrides.clear()


# ═══════════════════════ GET /indicadores/semanales ═══════════════════════

def test_listado_sin_filtros_devuelve_todas_las_semanas(cliente, datos):
    r = cliente().get("/api/v1/indicadores/semanales")
    assert r.status_code == 200
    cuerpo = r.json()
    assert cuerpo["total"] == 3
    assert len(cuerpo["items"]) == 3


def test_orden_es_por_anio_y_semana_iso_ascendente(cliente, datos):
    cuerpo = cliente().get("/api/v1/indicadores/semanales").json()
    semanas = [item["semana_iso"] for item in cuerpo["items"]]
    assert semanas == [1, 2, 10]


def test_ei_none_no_se_confunde_con_cero(cliente, datos):
    cuerpo = cliente().get("/api/v1/indicadores/semanales").json()
    semana_2 = next(item for item in cuerpo["items"] if item["semana_iso"] == 2)
    assert semana_2["ei"] is None


def test_filtro_por_fecha_desde(cliente, datos):
    r = cliente().get("/api/v1/indicadores/semanales", params={"desde": "2025-02-01"})
    cuerpo = r.json()
    assert cuerpo["total"] == 1
    assert cuerpo["items"][0]["semana_iso"] == 10


def test_filtro_por_fecha_hasta(cliente, datos):
    r = cliente().get("/api/v1/indicadores/semanales", params={"hasta": "2025-01-10"})
    cuerpo = r.json()
    assert cuerpo["total"] == 1
    assert cuerpo["items"][0]["semana_iso"] == 1


def test_filtro_por_rango_de_fechas(cliente, datos):
    r = cliente().get(
        "/api/v1/indicadores/semanales",
        params={"desde": "2025-01-10", "hasta": "2025-02-01"},
    )
    cuerpo = r.json()
    assert cuerpo["total"] == 1
    assert cuerpo["items"][0]["semana_iso"] == 2


def test_filtro_por_fase_preprueba(cliente, datos):
    r = cliente().get("/api/v1/indicadores/semanales", params={"fase": "PREPRUEBA"})
    assert r.json()["total"] == 2


def test_filtro_por_fase_posprueba(cliente, datos):
    r = cliente().get("/api/v1/indicadores/semanales", params={"fase": "POSPRUEBA"})
    cuerpo = r.json()
    assert cuerpo["total"] == 1
    assert cuerpo["items"][0]["semana_iso"] == 10


def test_filtro_por_fase_no_distingue_mayusculas(cliente, datos):
    r = cliente().get("/api/v1/indicadores/semanales", params={"fase": "posprueba"})
    assert r.json()["total"] == 1


def test_sin_datos_devuelve_lista_vacia(cliente, sesion):
    app.dependency_overrides[get_db] = lambda: sesion
    app.dependency_overrides[usuario_actual] = lambda: usuario("administrador")
    r = TestClient(app).get("/api/v1/indicadores/semanales")
    assert r.status_code == 200
    assert r.json() == {"items": [], "total": 0}


# ═══════════════════════ Permisos ═══════════════════════

def test_administrador_puede_leer(cliente, datos):
    assert cliente("administrador").get("/api/v1/indicadores/semanales").status_code == 200


def test_gerencia_puede_leer(cliente, datos):
    assert cliente("gerencia").get("/api/v1/indicadores/semanales").status_code == 200


def test_almacen_no_puede_leer_indicadores(cliente, datos):
    """Solo administrador/gerencia: el Dashboard de indicadores no es para almacén."""
    r = cliente("almacen").get("/api/v1/indicadores/semanales")
    assert r.status_code == 403
