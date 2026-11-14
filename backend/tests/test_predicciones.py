"""Pruebas de caracterización de app/api/v1/predicciones.py — RF08.

Solo lectura: el router no expone escritura porque las predicciones las
genera exclusivamente el job diario (app/ml/predict.py). Este archivo fija
el comportamiento actual del único endpoint antes de refactorizarlo.
"""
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
from app.models import Base, Especie, Familia, ModeloML, PrediccionDemanda, Producto, UnidadMedida

TABLAS = [
    Familia.__table__,
    Especie.__table__,
    UnidadMedida.__table__,
    Producto.__table__,
    ModeloML.__table__,
    PrediccionDemanda.__table__,
]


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
    familia = Familia(codigo="FIL", nombre="FILETE")
    especie = Especie(codigo="CAB", nombre="Caballa")
    unidad = UnidadMedida(nombre="Caja", abreviatura="CJA")
    sesion.add_all([familia, especie, unidad])
    sesion.flush()

    producto = Producto(
        codigo_sku="SKU-001", nombre="Filete de caballa",
        familia_id=familia.id, especie_id=especie.id, unidad_id=unidad.id,
        stock_minimo=Decimal("10"), stock_maximo=Decimal("100"),
        lead_time_dias=14, nivel_servicio=Decimal("0.95"), activo=True,
    )
    otro_producto = Producto(
        codigo_sku="SKU-002", nombre="Grated de sardina",
        familia_id=familia.id, especie_id=especie.id, unidad_id=unidad.id,
        stock_minimo=Decimal("10"), stock_maximo=Decimal("100"),
        lead_time_dias=14, nivel_servicio=Decimal("0.95"), activo=True,
    )
    sesion.add_all([producto, otro_producto])
    sesion.flush()

    modelo = ModeloML(nombre="modelo-v1", algoritmo="lightgbm", version=1, activo=True)
    sesion.add(modelo)
    sesion.flush()

    sesion.add_all([
        PrediccionDemanda(
            producto_id=producto.id, modelo_id=modelo.id,
            anio=2025, semana_iso=10, demanda_predicha=Decimal("120.50"),
        ),
        PrediccionDemanda(
            producto_id=producto.id, modelo_id=modelo.id,
            anio=2025, semana_iso=8, demanda_predicha=Decimal("100.00"),
        ),
        PrediccionDemanda(
            producto_id=otro_producto.id, modelo_id=modelo.id,
            anio=2025, semana_iso=9, demanda_predicha=Decimal("50.00"),
        ),
    ])
    sesion.commit()
    return SimpleNamespace(producto=producto.id, otro_producto=otro_producto.id)


@pytest.fixture
def cliente(sesion):
    app.dependency_overrides[get_db] = lambda: sesion

    def como(rol: str = "administrador") -> TestClient:
        app.dependency_overrides[usuario_actual] = lambda: usuario(rol)
        return TestClient(app)

    yield como
    app.dependency_overrides.clear()


# ═══════════════════════ GET /predicciones/{producto_id} ═══════════════════════

def test_devuelve_solo_las_predicciones_del_producto_pedido(cliente, datos):
    r = cliente().get(f"/api/v1/predicciones/{datos.producto}")
    assert r.status_code == 200
    cuerpo = r.json()
    assert len(cuerpo) == 2
    assert all(p["producto_id"] == datos.producto for p in cuerpo)


def test_orden_es_por_anio_y_semana_iso_ascendente(cliente, datos):
    cuerpo = cliente().get(f"/api/v1/predicciones/{datos.producto}").json()
    semanas = [p["semana_iso"] for p in cuerpo]
    assert semanas == [8, 10]


def test_incluye_sku_y_nombre_del_producto(cliente, datos):
    cuerpo = cliente().get(f"/api/v1/predicciones/{datos.producto}").json()
    assert cuerpo[0]["codigo_sku"] == "SKU-001"
    assert cuerpo[0]["producto"] == "Filete de caballa"


def test_producto_sin_predicciones_devuelve_lista_vacia(cliente, datos, sesion):
    from app.models import Familia

    familia = sesion.get(Familia, 1)
    otro = Producto(
        codigo_sku="SKU-003", nombre="Sin predicciones",
        familia_id=familia.id, especie_id=1, unidad_id=1,
        stock_minimo=Decimal("10"), stock_maximo=Decimal("100"),
        lead_time_dias=14, nivel_servicio=Decimal("0.95"), activo=True,
    )
    sesion.add(otro)
    sesion.commit()

    r = cliente().get(f"/api/v1/predicciones/{otro.id}")
    assert r.status_code == 200
    assert r.json() == []


def test_producto_inexistente_es_404(cliente, datos):
    r = cliente().get("/api/v1/predicciones/9999")
    assert r.status_code == 404


# ═══════════════════════ Permisos ═══════════════════════

def test_almacen_no_puede_leer_predicciones(cliente, datos):
    r = cliente("almacen").get(f"/api/v1/predicciones/{datos.producto}")
    assert r.status_code == 403


def test_gerencia_puede_leer_predicciones(cliente, datos):
    r = cliente("gerencia").get(f"/api/v1/predicciones/{datos.producto}")
    assert r.status_code == 200
