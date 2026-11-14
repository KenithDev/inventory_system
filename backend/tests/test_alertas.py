"""Pruebas de alertas.py — RF05.

Qué se prueba aquí y qué NO
───────────────────────────
Estas pruebas usan SQLite en memoria y cubren la lógica de la aplicación:
filtro por estado, paginación y el flujo de atender una alerta.

Lo que NO se prueba aquí es la generación de la alerta: eso lo hace el
trigger `fn_actualizar_stock()`, escrito en PL/pgSQL, y se cubre en
test_kardex_postgres.py contra la base real. Aquí las filas de `alertas` se
insertan a mano, como si el trigger ya hubiera corrido.
"""
from datetime import datetime, timedelta, timezone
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
from app.models import (
    Alerta,
    Almacen,
    Base,
    Cliente,
    Especie,
    Familia,
    Lote,
    Pedido,
    Producto,
    Rol,
    UnidadMedida,
    Usuario,
)

TABLAS = [
    Rol.__table__,
    Usuario.__table__,
    Familia.__table__,
    Especie.__table__,
    UnidadMedida.__table__,
    Almacen.__table__,
    Producto.__table__,
    Lote.__table__,
    # Una alerta puede apuntar a un pedido en vez de a un producto (RF11);
    # el listado y el detalle hacen ese join aunque las pruebas de aquí no
    # usen alertas de despacho.
    Cliente.__table__,
    Pedido.__table__,
    Alerta.__table__,
]

AHORA = datetime(2026, 7, 15, 10, 0, tzinfo=timezone.utc)  # noqa: UP017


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
        id=1, username=f"u_{rol}", email=f"{rol}@x.pe", nombres=f"Usuario {rol}",
        activo=True, rol=SimpleNamespace(nombre=rol),
    )


@pytest.fixture
def datos(sesion):
    rol = Rol(id=1, nombre="almacen", descripcion="Operario")
    sesion.add(rol)
    sesion.flush()
    sesion.add(Usuario(
        id=1, rol_id=rol.id, username="u_almacen", email="almacen@x.pe",
        password_hash="x", nombres="Usuario almacen", activo=True,
    ))

    fam = Familia(codigo="FIL", nombre="FILETE")
    esp = Especie(codigo="CAB", nombre="Caballa")
    uni = UnidadMedida(nombre="Caja", abreviatura="CJA")
    sesion.add_all([fam, esp, uni])
    sesion.flush()

    activo = Producto(
        codigo_sku="FIL-C", nombre="Filete de caballa", familia_id=fam.id, especie_id=esp.id,
        unidad_id=uni.id, stock_minimo=Decimal("100"), stock_maximo=Decimal("1000"),
        lead_time_dias=14, nivel_servicio=Decimal("0.95"), activo=True,
    )
    sesion.add(activo)
    sesion.flush()

    pendiente = Alerta(
        producto_id=activo.id, tipo="MINIMO", nivel="ALTA",
        mensaje="El stock cayó por debajo del mínimo.",
        valor_referencia=Decimal("100"), valor_actual=Decimal("80"),
        generada_en=AHORA, estado="PENDIENTE",
    )
    atendida = Alerta(
        producto_id=activo.id, tipo="VENCIMIENTO", nivel="MEDIA",
        mensaje="Lote próximo a vencer.",
        generada_en=AHORA - timedelta(days=1), estado="ATENDIDA",
        atendida_por=1, atendida_en=AHORA - timedelta(hours=1),
    )
    sesion.add_all([pendiente, atendida])
    sesion.commit()

    return SimpleNamespace(producto=activo.id, pendiente=pendiente.id, atendida=atendida.id)


@pytest.fixture
def cliente(sesion):
    app.dependency_overrides[get_db] = lambda: sesion

    # Alertas ya no es de almacén: es de administrador/gerencia (lectura) y
    # administrador (atender). El valor por defecto pasa a "administrador".
    def como(rol: str = "administrador") -> TestClient:
        app.dependency_overrides[usuario_actual] = lambda: usuario(rol)
        return TestClient(app)

    yield como
    app.dependency_overrides.clear()


# ═══════════════════════ GET /alertas ═══════════════════════

def test_lista_todas_sin_filtro(cliente, datos):
    r = cliente().get("/api/v1/alertas")
    assert r.status_code == 200
    cuerpo = r.json()
    assert cuerpo["total"] == 2
    assert {i["id"] for i in cuerpo["items"]} == {datos.pendiente, datos.atendida}


def test_filtra_por_estado_pendiente(cliente, datos):
    r = cliente().get("/api/v1/alertas", params={"estado": "PENDIENTE"})
    assert r.status_code == 200
    cuerpo = r.json()
    assert cuerpo["total"] == 1
    assert cuerpo["items"][0]["id"] == datos.pendiente
    assert cuerpo["items"][0]["estado"] == "PENDIENTE"
    assert cuerpo["items"][0]["codigo_sku"] == "FIL-C"


def test_filtra_por_estado_es_insensible_a_mayusculas(cliente, datos):
    r = cliente().get("/api/v1/alertas", params={"estado": "pendiente"})
    assert r.status_code == 200
    assert r.json()["total"] == 1


def test_estado_invalido_devuelve_422(cliente, datos):
    r = cliente().get("/api/v1/alertas", params={"estado": "NO_EXISTE"})
    assert r.status_code == 422


def test_alerta_atendida_muestra_quien_la_atendio(cliente, datos):
    r = cliente().get("/api/v1/alertas", params={"estado": "ATENDIDA"})
    item = r.json()["items"][0]
    assert item["atendida_por"] == 1
    assert item["atendida_por_nombre"] == "Usuario almacen"
    assert item["atendida_en"] is not None


# ═══════════════════════ PATCH /alertas/{id}/atender ═══════════════════════

def test_atender_marca_estado_y_responsable(cliente, datos):
    r = cliente().patch(f"/api/v1/alertas/{datos.pendiente}/atender")
    assert r.status_code == 200
    cuerpo = r.json()
    assert cuerpo["estado"] == "ATENDIDA"
    assert cuerpo["atendida_por"] == 1
    assert cuerpo["atendida_en"] is not None


def test_atender_alerta_ya_atendida_devuelve_409(cliente, datos):
    r = cliente().patch(f"/api/v1/alertas/{datos.atendida}/atender")
    assert r.status_code == 409


def test_atender_alerta_inexistente_devuelve_404(cliente, datos):
    r = cliente().patch("/api/v1/alertas/9999/atender")
    assert r.status_code == 404
