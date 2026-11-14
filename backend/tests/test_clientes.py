"""Pruebas de app/api/v1/clientes.py.

Antes de este módulo, un cliente solo podía crearse como efecto colateral de
una venta (app/services/ventas.py) o listarse de solo lectura desde
GET /despachos/clientes. Aquí se cubre el CRUD nuevo: paginación y búsqueda,
alta con validación de documento, edición parcial, baja lógica y permisos.
"""
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import get_db
from app.core.deps import usuario_actual
from app.main import app
from app.models import Base, Cliente

TABLAS = [Cliente.__table__]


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
    """3 clientes activos y 1 inactivo."""
    clientes = [
        Cliente(ruc="10000000001", razon_social="Distribuidora Mar Azul", canal="mayorista",
                activo=True),
        Cliente(ruc="20000000002", razon_social="Bodega Los Pinos", canal="minorista",
                activo=True),
        Cliente(ruc="12345678", razon_social="Juan Perez", canal=None, activo=True),
        Cliente(ruc="99999999", razon_social="Cliente antiguo", canal=None, activo=False),
    ]
    sesion.add_all(clientes)
    sesion.commit()
    return SimpleNamespace(clientes=clientes)


@pytest.fixture
def cliente(sesion):
    app.dependency_overrides[get_db] = lambda: sesion

    def como(rol: str = "administrador") -> TestClient:
        app.dependency_overrides[usuario_actual] = lambda: usuario(rol)
        return TestClient(app)

    yield como
    app.dependency_overrides.clear()


# ═══════════════════════ GET: paginación y filtros ═══════════════════════

def test_listado_solo_devuelve_activos_por_defecto(cliente, datos):
    r = cliente().get("/api/v1/clientes")
    assert r.status_code == 200
    cuerpo = r.json()
    assert cuerpo["total"] == 3
    assert all(c["activo"] for c in cuerpo["items"])


def test_listado_con_activo_false(cliente, datos):
    r = cliente().get("/api/v1/clientes", params={"activo": False})
    assert r.json()["total"] == 1


def test_busqueda_por_razon_social(cliente, datos):
    r = cliente().get("/api/v1/clientes", params={"texto": "pinos"})
    cuerpo = r.json()
    assert cuerpo["total"] == 1
    assert cuerpo["items"][0]["razon_social"] == "Bodega Los Pinos"


def test_busqueda_por_documento(cliente, datos):
    r = cliente().get("/api/v1/clientes", params={"texto": "12345678"})
    assert r.json()["total"] == 1


def test_paginacion(cliente, datos):
    r = cliente().get("/api/v1/clientes", params={"tamano": 2, "pagina": 1})
    cuerpo = r.json()
    assert len(cuerpo["items"]) == 2
    assert cuerpo["paginas"] == 2


# ═══════════════════════ POST ═══════════════════════

def test_crear_cliente_con_ruc(cliente, datos):
    r = cliente().post(
        "/api/v1/clientes",
        json={"ruc": "20555555551", "razon_social": "Nuevo Cliente SAC"},
    )
    assert r.status_code == 201
    assert r.json()["activo"] is True


def test_crear_cliente_con_dni(cliente, datos):
    r = cliente().post(
        "/api/v1/clientes", json={"ruc": "87654321", "razon_social": "Maria Lopez"}
    )
    assert r.status_code == 201


def test_rechaza_documento_con_longitud_invalida(cliente, datos):
    r = cliente().post(
        "/api/v1/clientes", json={"ruc": "12345", "razon_social": "X"}
    )
    assert r.status_code == 422


def test_no_se_puede_repetir_el_documento(cliente, datos):
    r = cliente().post(
        "/api/v1/clientes",
        json={"ruc": "10000000001", "razon_social": "Otra razón social"},
    )
    assert r.status_code == 409


# ═══════════════════════ PATCH ═══════════════════════

def test_editar_razon_social(cliente, datos):
    id_ = cliente().get("/api/v1/clientes", params={"texto": "Juan Perez"}).json()["items"][0]["id"]
    r = cliente().patch(f"/api/v1/clientes/{id_}", json={"razon_social": "Juan Perez Diaz"})
    assert r.status_code == 200
    assert r.json()["razon_social"] == "Juan Perez Diaz"


def test_patch_vacio_se_rechaza(cliente, datos):
    id_ = cliente().get("/api/v1/clientes", params={"texto": "Juan Perez"}).json()["items"][0]["id"]
    assert cliente().patch(f"/api/v1/clientes/{id_}", json={}).status_code == 422


def test_patch_no_puede_repetir_documento_de_otro(cliente, datos):
    id_ = cliente().get("/api/v1/clientes", params={"texto": "Juan Perez"}).json()["items"][0]["id"]
    r = cliente().patch(f"/api/v1/clientes/{id_}", json={"ruc": "10000000001"})
    assert r.status_code == 409


def test_patch_de_cliente_inexistente_es_404(cliente, datos):
    assert cliente().patch("/api/v1/clientes/9999", json={"razon_social": "X"}).status_code == 404


# ═══════════════════════ DELETE lógico ═══════════════════════

def test_delete_desactiva_pero_no_borra(cliente, datos, sesion):
    id_ = cliente().get("/api/v1/clientes", params={"texto": "Juan Perez"}).json()["items"][0]["id"]

    r = cliente().delete(f"/api/v1/clientes/{id_}")
    assert r.status_code == 200
    assert r.json()["activo"] is False

    assert sesion.get(Cliente, id_) is not None
    assert cliente().get("/api/v1/clientes").json()["total"] == 2


# ═══════════════════════ Permisos ═══════════════════════

def test_almacen_puede_leer_clientes(cliente, datos):
    assert cliente("almacen").get("/api/v1/clientes").status_code == 200


def test_almacen_no_puede_crear_clientes(cliente, datos):
    r = cliente("almacen").post(
        "/api/v1/clientes", json={"ruc": "20555555551", "razon_social": "X"}
    )
    assert r.status_code == 403


def test_gerencia_no_puede_borrar_clientes(cliente, datos):
    id_ = cliente().get("/api/v1/clientes", params={"texto": "Juan Perez"}).json()["items"][0]["id"]
    assert cliente("gerencia").delete(f"/api/v1/clientes/{id_}").status_code == 403
