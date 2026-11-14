"""Pruebas de reabastecimiento.py — RF09 · RF10.

Qué se prueba aquí y qué NO
───────────────────────────
Estas pruebas usan SQLite en memoria y cubren la capa de la API: filtro por
estado, la transición PENDIENTE→APROBADA/RECHAZADA y el control de roles.
La generación de la sugerencia (`app/ml/predict.py::generar_sugerencias`) se
cubre en tests/test_ml_predict.py; aquí las filas se insertan a mano, como si
el job diario ya hubiera corrido.
"""
from datetime import date, datetime, timedelta, timezone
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
    Almacen,
    Base,
    Especie,
    Familia,
    Producto,
    Rol,
    SugerenciaReabastecimiento,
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
    SugerenciaReabastecimiento.__table__,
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

    producto = Producto(
        codigo_sku="FIL-C", nombre="Filete de caballa", familia_id=fam.id, especie_id=esp.id,
        unidad_id=uni.id, stock_minimo=Decimal("100"), stock_maximo=Decimal("1000"),
        activo=True,
    )
    producto_2 = Producto(
        codigo_sku="FIL-D", nombre="Filete de dorado", familia_id=fam.id, especie_id=esp.id,
        unidad_id=uni.id, stock_minimo=Decimal("50"), stock_maximo=Decimal("500"), activo=True,
    )
    sesion.add_all([producto, producto_2])
    sesion.flush()

    # Déficit (rop - stock) = 70: la más urgente de las dos PENDIENTE.
    pendiente = SugerenciaReabastecimiento(
        producto_id=producto.id, cantidad_sugerida=Decimal("200"),
        stock_actual_momento=Decimal("50"), punto_reorden_momento=Decimal("120"),
        demanda_predicha_momento=Decimal("140.00"),
        fecha_propuesta=AHORA.date() + timedelta(days=7),
        fecha_generacion=AHORA, estado="PENDIENTE",
    )
    # Déficit = 10: mucho menos urgente, debe listarse DESPUÉS de `pendiente`
    # a pesar de tener una fecha_generacion más reciente.
    pendiente_baja_prioridad = SugerenciaReabastecimiento(
        producto_id=producto_2.id, cantidad_sugerida=Decimal("30"),
        stock_actual_momento=Decimal("90"), punto_reorden_momento=Decimal("100"),
        fecha_generacion=AHORA + timedelta(hours=1), estado="PENDIENTE",
    )
    aprobada = SugerenciaReabastecimiento(
        producto_id=producto.id, cantidad_sugerida=Decimal("80"),
        stock_actual_momento=Decimal("30"), punto_reorden_momento=Decimal("60"),
        fecha_generacion=AHORA - timedelta(days=1), estado="APROBADA",
        usuario_decision_id=1, fecha_decision=AHORA - timedelta(hours=1),
    )
    sesion.add_all([pendiente, pendiente_baja_prioridad, aprobada])
    sesion.commit()

    return SimpleNamespace(
        producto=producto.id, pendiente=pendiente.id,
        pendiente_baja_prioridad=pendiente_baja_prioridad.id, aprobada=aprobada.id,
    )


@pytest.fixture
def cliente(sesion):
    app.dependency_overrides[get_db] = lambda: sesion

    # Reabastecimiento ya no es de almacén: es admin/gerencia. El valor por
    # defecto pasa a "administrador" para que las pruebas de lógica de
    # negocio (filtros, orden) no dependan de un rol que perdió el acceso.
    def como(rol: str = "administrador") -> TestClient:
        app.dependency_overrides[usuario_actual] = lambda: usuario(rol)
        return TestClient(app)

    yield como
    app.dependency_overrides.clear()


# ═══════════════════════ GET /reabastecimiento/sugerencias ═══════════════════════

def test_lista_pendientes_por_defecto(cliente, datos):
    r = cliente().get("/api/v1/reabastecimiento/sugerencias")
    assert r.status_code == 200
    cuerpo = r.json()
    assert {i["id"] for i in cuerpo} == {datos.pendiente, datos.pendiente_baja_prioridad}


def test_ordena_por_prioridad_deficit_descendente(cliente, datos):
    # `pendiente` (déficit=70) debe ir ANTES que `pendiente_baja_prioridad`
    # (déficit=10), aunque esta última tenga fecha_generacion más reciente.
    r = cliente().get("/api/v1/reabastecimiento/sugerencias")
    cuerpo = r.json()
    assert [i["id"] for i in cuerpo] == [datos.pendiente, datos.pendiente_baja_prioridad]


def test_incluye_demanda_predicha_y_fecha_propuesta(cliente, datos):
    r = cliente().get("/api/v1/reabastecimiento/sugerencias")
    item = next(i for i in r.json() if i["id"] == datos.pendiente)
    assert item["demanda_predicha_momento"] == 140.0
    assert item["fecha_propuesta"] is not None


def test_filtra_por_estado_aprobada(cliente, datos):
    r = cliente().get("/api/v1/reabastecimiento/sugerencias", params={"estado": "APROBADA"})
    assert r.status_code == 200
    cuerpo = r.json()
    assert len(cuerpo) == 1
    assert cuerpo[0]["id"] == datos.aprobada
    assert cuerpo[0]["usuario_decision_nombre"] == "Usuario almacen"


def test_estado_invalido_devuelve_422(cliente, datos):
    r = cliente().get("/api/v1/reabastecimiento/sugerencias", params={"estado": "NO_EXISTE"})
    assert r.status_code == 422


def test_gerencia_puede_consultar(cliente, datos):
    r = cliente("gerencia").get("/api/v1/reabastecimiento/sugerencias")
    assert r.status_code == 200


# ═══════════════════════ PATCH /reabastecimiento/sugerencias/{id} ═══════════════════════

def test_almacen_no_puede_decidir(cliente, datos):
    r = cliente("almacen").patch(
        f"/api/v1/reabastecimiento/sugerencias/{datos.pendiente}", json={"decision": "APROBADA"},
    )
    assert r.status_code == 403


def test_administrador_rechaza_sugerencia(cliente, datos):
    r = cliente("administrador").patch(
        f"/api/v1/reabastecimiento/sugerencias/{datos.pendiente}", json={"decision": "RECHAZADA"},
    )
    assert r.status_code == 200
    assert r.json()["estado"] == "RECHAZADA"


def test_gerencia_no_puede_decidir(cliente, datos):
    r = cliente("gerencia").patch(
        f"/api/v1/reabastecimiento/sugerencias/{datos.pendiente}", json={"decision": "APROBADA"},
    )
    assert r.status_code == 403


def test_decision_invalida_devuelve_422(cliente, datos):
    r = cliente("administrador").patch(
        f"/api/v1/reabastecimiento/sugerencias/{datos.pendiente}", json={"decision": "TAL_VEZ"},
    )
    assert r.status_code == 422


def test_decidir_sugerencia_ya_decidida_devuelve_409(cliente, datos):
    r = cliente("administrador").patch(
        f"/api/v1/reabastecimiento/sugerencias/{datos.aprobada}", json={"decision": "RECHAZADA"},
    )
    assert r.status_code == 409


def test_decidir_sugerencia_inexistente_devuelve_404(cliente, datos):
    r = cliente("administrador").patch(
        "/api/v1/reabastecimiento/sugerencias/9999", json={"decision": "APROBADA"},
    )
    assert r.status_code == 404


def test_ordena_primero_la_semana_mas_reciente(sesion, cliente, datos):
    # Déficit enorme, pero de una semana vieja: la fecha manda sobre la prioridad.
    producto_id = sesion.get(SugerenciaReabastecimiento, datos.pendiente).producto_id
    vieja = SugerenciaReabastecimiento(
        producto_id=producto_id, cantidad_sugerida=Decimal("900"),
        stock_actual_momento=Decimal("0"), punto_reorden_momento=Decimal("900"),
        fecha_generacion=AHORA, estado="PENDIENTE", fecha_corte=date(2026, 4, 6),
    )
    sesion.add(vieja)
    sesion.commit()

    cuerpo = cliente().get("/api/v1/reabastecimiento/sugerencias").json()

    assert [i["id"] for i in cuerpo] == [
        datos.pendiente, datos.pendiente_baja_prioridad, vieja.id,
    ]
    assert cuerpo[-1]["semana"] == "2026-04-06"
