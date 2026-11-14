"""Pruebas de app/api/v1/activos.py — Bloque B del Plan de Fase 2.

CRUD generado con app/core/crud_factory.py, igual que app/api/v1/catalogos.py:
estas pruebas cubren lo mismo que tests/test_catalogos.py cubre para los
catálogos (listar/crear/duplicado/editar/permisos), más el caso propio de
activos de FK opcional (almacen_id / responsable_usuario_id pueden venir
vacíos sin disparar un 422).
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
from app.models import Activo, Almacen, Base, Rol, Usuario

TABLAS = [Activo.__table__, Almacen.__table__, Rol.__table__, Usuario.__table__]


@pytest.fixture
def sesion():
    motor = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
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
    almacen = Almacen(codigo="ALM-01", nombre="Almacén Central")
    rol = Rol(nombre="administrador")
    sesion.add_all([almacen, rol])
    sesion.flush()
    resp = Usuario(
        rol_id=rol.id, username="admin", email="admin@x.pe",
        password_hash="x", nombres="Admin", activo=True,
    )
    sesion.add(resp)
    sesion.commit()
    return SimpleNamespace(almacen=almacen.id, responsable=resp.id)


@pytest.fixture
def cliente(sesion):
    app.dependency_overrides[get_db] = lambda: sesion

    def como(rol: str = "administrador") -> TestClient:
        app.dependency_overrides[usuario_actual] = lambda: usuario(rol)
        return TestClient(app)

    yield como
    app.dependency_overrides.clear()


def _payload(**overrides):
    base = {
        "codigo_interno": "ACT-001",
        "nombre": "Laptop Dell",
        "categoria": "COMPUTO",
        "numero_serie": "SN-0001",
    }
    base.update(overrides)
    return base


def test_crear_activo_minimo(cliente, datos):
    r = cliente().post("/api/v1/activos", json=_payload())
    assert r.status_code == 201
    cuerpo = r.json()
    assert cuerpo["codigo_interno"] == "ACT-001"
    assert cuerpo["estado"] == "OPERATIVO"
    assert cuerpo["almacen_id"] is None
    assert cuerpo["responsable_usuario_id"] is None


def test_crear_activo_con_referencias(cliente, datos):
    r = cliente().post(
        "/api/v1/activos",
        json=_payload(almacen_id=datos.almacen, responsable_usuario_id=datos.responsable),
    )
    assert r.status_code == 201
    assert r.json()["almacen_id"] == datos.almacen


def test_categoria_invalida_es_422(cliente, datos):
    r = cliente().post("/api/v1/activos", json=_payload(categoria="NO_EXISTE"))
    assert r.status_code == 422


def test_almacen_inexistente_es_422(cliente, datos):
    r = cliente().post("/api/v1/activos", json=_payload(almacen_id=9999))
    assert r.status_code == 422


def test_no_se_repite_el_codigo_interno(cliente, datos):
    cliente().post("/api/v1/activos", json=_payload())
    r = cliente().post("/api/v1/activos", json=_payload(numero_serie="SN-0002"))
    assert r.status_code == 409


def test_listar_activos(cliente, datos):
    cliente().post("/api/v1/activos", json=_payload())
    r = cliente().get("/api/v1/activos")
    assert r.status_code == 200
    assert len(r.json()) == 1


def test_editar_activo(cliente, datos):
    creado = cliente().post("/api/v1/activos", json=_payload()).json()
    r = cliente().patch(
        f"/api/v1/activos/{creado['id']}",
        json=_payload(estado="EN_REPARACION"),
    )
    assert r.status_code == 200
    assert r.json()["estado"] == "EN_REPARACION"


def test_eliminar_activo(cliente, datos):
    creado = cliente().post("/api/v1/activos", json=_payload()).json()
    r = cliente().delete(f"/api/v1/activos/{creado['id']}")
    assert r.status_code == 204


def test_almacen_puede_leer_activos(cliente, datos):
    cliente().post("/api/v1/activos", json=_payload())
    assert cliente("almacen").get("/api/v1/activos").status_code == 200


def test_almacen_no_puede_editar_activos(cliente, datos):
    creado = cliente().post("/api/v1/activos", json=_payload()).json()
    r = cliente("almacen").patch(
        f"/api/v1/activos/{creado['id']}", json={"estado": "EN_REPARACION"},
    )
    assert r.status_code == 403


def test_almacen_no_puede_eliminar_activos(cliente, datos):
    creado = cliente().post("/api/v1/activos", json=_payload()).json()
    r = cliente("almacen").delete(f"/api/v1/activos/{creado['id']}")
    assert r.status_code == 403


# ═══════════ Formulario reducido: almacén registra su propio equipo ═══════════

def _payload_almacen(**overrides):
    base = {
        "nombre": "Laptop de almacén",
        "marca": "Dell",
        "numero_serie": "SN-ALM-001",
        "anio_compra": 2024,
        "anio_fabricacion": 2023,
    }
    base.update(overrides)
    return base


def test_almacen_puede_registrar_su_equipo_con_formulario_reducido(cliente, datos):
    r = cliente("almacen").post("/api/v1/activos", json=_payload_almacen())
    assert r.status_code == 201
    cuerpo = r.json()
    assert cuerpo["nombre"] == "Laptop de almacén"
    assert cuerpo["numero_serie"] == "SN-ALM-001"
    assert cuerpo["categoria"] == "OTRO"
    assert cuerpo["estado"] == "OPERATIVO"
    assert cuerpo["codigo_interno"].startswith("EQ-")
    # Queda a nombre de quien lo registró, no de un tercero.
    assert cuerpo["responsable_usuario_id"] == 1
    assert cuerpo["almacen_id"] is None


def test_almacen_no_puede_colar_campos_de_administrador(cliente, datos):
    r = cliente("almacen").post(
        "/api/v1/activos", json=_payload_almacen(categoria="COMPUTO"),
    )
    assert r.status_code == 422


def test_almacen_no_puede_registrar_equipo_sin_numero_de_serie(cliente, datos):
    payload = _payload_almacen()
    del payload["numero_serie"]
    r = cliente("almacen").post("/api/v1/activos", json=payload)
    assert r.status_code == 422


def test_almacen_no_repite_numero_de_serie(cliente, datos):
    cliente("almacen").post("/api/v1/activos", json=_payload_almacen())
    r = cliente("almacen").post("/api/v1/activos", json=_payload_almacen())
    assert r.status_code == 409
