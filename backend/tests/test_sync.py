"""Pruebas de sync.py — RF07.

Cubre el criterio de aceptación central: reenviar el mismo lote no duplica
filas del kardex, y el motivo (UNIQUE sobre uuid_operacion) queda anotado en
sync_log en vez de fallar la petición.
"""
import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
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
    MovimientoInventario,
    Producto,
    Rol,
    StockActual,
    SyncLog,
    TipoMovimiento,
    Ubicacion,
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
    Ubicacion.__table__,
    Producto.__table__,
    TipoMovimiento.__table__,
    MovimientoInventario.__table__,
    StockActual.__table__,
    SyncLog.__table__,
]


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
    alm = Almacen(codigo="ALM", nombre="Principal")
    sesion.add_all([fam, esp, uni, alm])
    sesion.flush()

    ub1 = Ubicacion(almacen_id=alm.id, codigo_qr="UB-A01", zona="A")
    entrada = TipoMovimiento(codigo="ENT_COMPRA", nombre="Entrada por compra", naturaleza="+")
    sesion.add_all([ub1, entrada])
    sesion.flush()

    # requiere_lote=False: este archivo cubre la idempotencia de sync, no la
    # exigencia de lote (Bloque D) — eso lo cubre tests/test_lotes.py.
    activo = Producto(
        codigo_sku="FIL-C", nombre="Filete de caballa", familia_id=fam.id, especie_id=esp.id,
        unidad_id=uni.id, stock_minimo=Decimal("100"), stock_maximo=Decimal("1000"),
        lead_time_dias=14, nivel_servicio=Decimal("0.95"), requiere_lote=False, activo=True,
    )
    sesion.add(activo)
    sesion.flush()
    sesion.commit()

    return SimpleNamespace(producto=activo.id, ub1=ub1.id, entrada=entrada.id)


@pytest.fixture
def cliente(sesion):
    app.dependency_overrides[get_db] = lambda: sesion

    def como(rol: str = "almacen") -> TestClient:
        app.dependency_overrides[usuario_actual] = lambda: usuario(rol)
        return TestClient(app)

    yield como
    app.dependency_overrides.clear()


def lote_valido(datos, cantidad_items: int = 3, uuids: list[str] | None = None) -> dict:
    uuids = uuids or [str(uuid.uuid4()) for _ in range(cantidad_items)]
    return {
        "movimientos": [
            {
                "producto_id": datos.producto,
                "ubicacion_id": datos.ub1,
                "tipo_movimiento_id": datos.entrada,
                "cantidad": "10",
                "uuid_operacion": u,
            }
            for u in uuids
        ]
    }


def test_reenviar_el_mismo_lote_no_duplica_el_kardex(cliente, sesion, datos):
    """CRITERIO DE ACEPTACIÓN (RF07): el mismo lote enviado dos veces no
    cambia el número de filas del kardex."""
    lote = lote_valido(datos)
    c = cliente()

    r1 = c.post("/api/v1/sync/movimientos", json=lote)
    assert r1.status_code == 200
    assert all(item["estado"] == "REGISTRADO" for item in r1.json()["resultados"])

    filas_tras_primer_envio = sesion.scalar(
        select(func.count()).select_from(MovimientoInventario)
    )

    r2 = c.post("/api/v1/sync/movimientos", json=lote)
    assert r2.status_code == 200
    assert all(item["estado"] == "DUPLICADO" for item in r2.json()["resultados"])

    filas_tras_segundo_envio = sesion.scalar(
        select(func.count()).select_from(MovimientoInventario)
    )
    assert filas_tras_segundo_envio == filas_tras_primer_envio

    # Cada intento (registrado o duplicado) queda anotado en sync_log.
    assert sesion.scalar(select(func.count()).select_from(SyncLog)) == 2 * len(
        lote["movimientos"]
    )


def test_un_uuid_invalido_no_bloquea_al_resto_del_lote(cliente, datos):
    lote = {
        "movimientos": [
            {
                "producto_id": 9999,  # no existe -> ERROR
                "ubicacion_id": datos.ub1,
                "tipo_movimiento_id": datos.entrada,
                "cantidad": "10",
                "uuid_operacion": str(uuid.uuid4()),
            },
            {
                "producto_id": datos.producto,  # válido -> REGISTRADO
                "ubicacion_id": datos.ub1,
                "tipo_movimiento_id": datos.entrada,
                "cantidad": "10",
                "uuid_operacion": str(uuid.uuid4()),
            },
        ]
    }

    r = cliente().post("/api/v1/sync/movimientos", json=lote)
    assert r.status_code == 200
    estados = [item["estado"] for item in r.json()["resultados"]]
    assert estados == ["ERROR", "REGISTRADO"]


def test_un_duplicado_a_mitad_del_lote_no_bloquea_a_los_que_siguen(cliente, sesion, datos):
    uuid_previo = str(uuid.uuid4())
    c = cliente()
    c.post("/api/v1/sync/movimientos", json=lote_valido(datos, uuids=[uuid_previo]))

    uuid_nuevo = str(uuid.uuid4())
    lote_mixto = lote_valido(datos, uuids=[uuid_previo, uuid_nuevo])

    r = c.post("/api/v1/sync/movimientos", json=lote_mixto)
    estados = {item["uuid_operacion"]: item["estado"] for item in r.json()["resultados"]}
    assert estados[uuid_previo] == "DUPLICADO"
    assert estados[uuid_nuevo] == "REGISTRADO"


def test_gerencia_no_puede_sincronizar(cliente, datos):
    r = cliente("gerencia").post("/api/v1/sync/movimientos", json=lote_valido(datos, 1))
    assert r.status_code == 403


def test_lote_vacio_se_rechaza(cliente):
    r = cliente().post("/api/v1/sync/movimientos", json={"movimientos": []})
    assert r.status_code == 422
