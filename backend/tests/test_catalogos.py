"""Pruebas de caracterización de app/api/v1/catalogos.py — RF02.

`familias` ya está cubierto en tests/test_productos.py. Este archivo cierra
el hueco de cobertura sobre `especies`, `unidades`, `almacenes` y
`ubicaciones` ANTES de reescribir el router con el factory genérico
(app/core/crud_factory.py): fija el comportamiento actual (status codes,
forma de la respuesta, casos 404/409/422) para que el refactor no lo cambie
por accidente.

Usa SQLite en memoria, igual que test_productos.py: no se emplea ninguna
característica exclusiva de PostgreSQL en estos endpoints.
"""
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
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
    TipoMovimiento,
    Ubicacion,
    UnidadMedida,
    Usuario,
)

TABLAS = [
    Familia.__table__,
    Especie.__table__,
    UnidadMedida.__table__,
    Almacen.__table__,
    Ubicacion.__table__,
    Producto.__table__,
    # Borrar un almacén comprueba que su ubicación no tenga historial, así
    # que esas dos tablas tienen que existir aunque queden vacías.
    Rol.__table__,
    Usuario.__table__,
    TipoMovimiento.__table__,
    MovimientoInventario.__table__,
    StockActual.__table__,
]


@pytest.fixture
def sesion():
    """Base SQLite en memoria, nueva y vacía para cada prueba."""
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
    """Un producto que referencia especie/unidad, para probar los 409 'en uso'."""
    familia = Familia(codigo="FIL", nombre="FILETE")
    especie = Especie(codigo="CAB", nombre="Caballa")
    unidad = UnidadMedida(nombre="Caja", abreviatura="CJA")
    almacen = Almacen(codigo="ALM-01", nombre="Almacén Central")
    sesion.add_all([familia, especie, unidad, almacen])
    sesion.flush()

    sesion.add(Producto(
        codigo_sku="SKU-001", nombre="Filete de caballa",
        familia_id=familia.id, especie_id=especie.id, unidad_id=unidad.id,
        stock_minimo=Decimal("10"), stock_maximo=Decimal("100"),
        lead_time_dias=14, nivel_servicio=Decimal("0.95"), activo=True,
    ))
    sesion.commit()
    return SimpleNamespace(
        familia=familia.id, especie=especie.id, unidad=unidad.id, almacen=almacen.id,
    )


@pytest.fixture
def cliente(sesion):
    """TestClient con la sesión real y el rol indicado por `como()`."""
    app.dependency_overrides[get_db] = lambda: sesion

    def como(rol: str = "administrador") -> TestClient:
        app.dependency_overrides[usuario_actual] = lambda: usuario(rol)
        return TestClient(app)

    yield como
    app.dependency_overrides.clear()


# ═══════════════════════ Especies ═══════════════════════

def test_listar_especies(cliente, datos):
    r = cliente().get("/api/v1/catalogos/especies")
    assert r.status_code == 200
    assert len(r.json()) == 1
    assert r.json()[0]["codigo"] == "CAB"


def test_crear_especie(cliente, datos):
    r = cliente().post(
        "/api/v1/catalogos/especies",
        json={"codigo": "SAR", "nombre": "Sardina", "nombre_cientifico": "Sardinops sagax"},
    )
    assert r.status_code == 201
    assert r.json()["nombre_cientifico"] == "Sardinops sagax"


def test_no_se_repite_el_codigo_de_especie(cliente, datos):
    r = cliente().post(
        "/api/v1/catalogos/especies", json={"codigo": "CAB", "nombre": "Otra caballa"}
    )
    assert r.status_code == 409


def test_editar_una_especie(cliente, datos):
    r = cliente().patch(
        f"/api/v1/catalogos/especies/{datos.especie}",
        json={"codigo": "CAB", "nombre": "Caballa del Pacífico"},
    )
    assert r.status_code == 200
    assert r.json()["nombre"] == "Caballa del Pacífico"


def test_editar_especie_inexistente_es_404(cliente, datos):
    r = cliente().patch(
        "/api/v1/catalogos/especies/9999", json={"codigo": "X", "nombre": "X"}
    )
    assert r.status_code == 404


def test_no_se_puede_borrar_una_especie_con_productos(cliente, datos):
    r = cliente().delete(f"/api/v1/catalogos/especies/{datos.especie}")
    assert r.status_code == 409
    assert "registro asociado" in r.json()["detail"]


def test_si_se_puede_borrar_una_especie_sin_productos(cliente, datos):
    creada = cliente().post(
        "/api/v1/catalogos/especies", json={"codigo": "TMP", "nombre": "Temporal"}
    )
    r = cliente().delete(f"/api/v1/catalogos/especies/{creada.json()['id']}")
    assert r.status_code == 204


# ═══════════════════════ Unidades de medida ═══════════════════════

def test_listar_unidades(cliente, datos):
    r = cliente().get("/api/v1/catalogos/unidades")
    assert r.status_code == 200
    assert len(r.json()) == 1


def test_crear_unidad(cliente, datos):
    r = cliente().post(
        "/api/v1/catalogos/unidades", json={"nombre": "Kilogramo", "abreviatura": "KG"}
    )
    assert r.status_code == 201


def test_no_se_repite_el_nombre_de_unidad(cliente, datos):
    r = cliente().post(
        "/api/v1/catalogos/unidades", json={"nombre": "Caja", "abreviatura": "CJ2"}
    )
    assert r.status_code == 409


def test_no_se_puede_borrar_una_unidad_en_uso(cliente, datos):
    r = cliente().delete(f"/api/v1/catalogos/unidades/{datos.unidad}")
    assert r.status_code == 409


def test_si_se_puede_borrar_una_unidad_sin_uso(cliente, datos):
    creada = cliente().post(
        "/api/v1/catalogos/unidades", json={"nombre": "Kilogramo", "abreviatura": "KG"}
    )
    r = cliente().delete(f"/api/v1/catalogos/unidades/{creada.json()['id']}")
    assert r.status_code == 204


def test_borrar_unidad_inexistente_es_404(cliente, datos):
    assert cliente().delete("/api/v1/catalogos/unidades/9999").status_code == 404


# ═══════════════════════ Almacenes ═══════════════════════

def test_listar_almacenes(cliente, datos):
    r = cliente().get("/api/v1/catalogos/almacenes")
    assert r.status_code == 200
    assert r.json()[0]["codigo"] == "ALM-01"


def test_crear_almacen(cliente, datos):
    r = cliente().post(
        "/api/v1/catalogos/almacenes",
        json={
            "codigo": "ALM-UNICACHI",
            "nombre": "Almacén Unicachi",
            "direccion": "Mercado Unicachi, Comas",
            "tipo": "PUNTO_VENTA",
        },
    )
    assert r.status_code == 201
    assert r.json()["nombre"] == "Almacén Unicachi"


def test_crear_almacen_sin_direccion_ni_tipo(cliente, datos):
    """Solo código y nombre son obligatorios: al abrir un local puede que
    todavía no haya dirección definida."""
    r = cliente().post(
        "/api/v1/catalogos/almacenes", json={"codigo": "ALM-02", "nombre": "Depósito"}
    )
    assert r.status_code == 201
    assert r.json()["direccion"] is None
    assert r.json()["tipo"] is None


def test_no_se_repite_el_codigo_de_almacen(cliente, datos):
    r = cliente().post(
        "/api/v1/catalogos/almacenes", json={"codigo": "ALM-01", "nombre": "Otro"}
    )
    assert r.status_code == 409


def test_editar_un_almacen(cliente, datos):
    r = cliente().patch(
        f"/api/v1/catalogos/almacenes/{datos.almacen}",
        json={"codigo": "ALM-01", "nombre": "Almacén Chancay", "tipo": "PRINCIPAL"},
    )
    assert r.status_code == 200
    assert r.json()["nombre"] == "Almacén Chancay"


def test_editar_almacen_inexistente_es_404(cliente, datos):
    r = cliente().patch(
        "/api/v1/catalogos/almacenes/9999", json={"codigo": "X", "nombre": "X"}
    )
    assert r.status_code == 404


def test_crear_un_almacen_crea_su_ubicacion_interna(cliente, datos, sesion):
    """El cliente solo da un nombre; el kardex necesita una ubicación."""
    r = cliente().post(
        "/api/v1/catalogos/almacenes", json={"codigo": "ALM-UNI", "nombre": "Unicachi"}
    )
    assert r.status_code == 201
    assert r.json()["ubicacion_id"] is not None

    ubicaciones = sesion.scalars(
        select(Ubicacion).where(Ubicacion.almacen_id == r.json()["id"])
    ).all()
    assert len(ubicaciones) == 1


def test_si_se_puede_borrar_un_almacen_sin_historial(cliente, datos):
    """Tener su ubicación interna no bloquea el borrado: la crea el sistema,
    no el usuario. Lo que bloquea es el historial de movimientos."""
    creado = cliente().post(
        "/api/v1/catalogos/almacenes", json={"codigo": "ALM-TMP", "nombre": "Temporal"}
    )
    r = cliente().delete(f"/api/v1/catalogos/almacenes/{creado.json()['id']}")
    assert r.status_code == 204


def test_no_se_puede_borrar_un_almacen_con_movimientos(cliente, datos, sesion):
    """Con historial en el kardex el borrado se rechaza con 409 en vez de
    reventar contra la clave foránea."""
    import uuid as uuid_pkg

    creado = cliente().post(
        "/api/v1/catalogos/almacenes", json={"codigo": "ALM-CON", "nombre": "Con uso"}
    ).json()

    rol = Rol(nombre="administrador")
    sesion.add(rol)
    sesion.flush()
    sesion.add(Usuario(
        id=1, rol_id=rol.id, username="admin", email="a@x.pe",
        password_hash="x", nombres="Admin", activo=True,
    ))
    tipo = TipoMovimiento(codigo="ENT_PRODUCCION", nombre="Producción", naturaleza="+")
    sesion.add(tipo)
    sesion.flush()
    sesion.add(MovimientoInventario(
        uuid_operacion=uuid_pkg.uuid4(),
        producto_id=sesion.scalar(select(Producto.id)),
        ubicacion_id=creado["ubicacion_id"],
        tipo_movimiento_id=tipo.id, usuario_id=1, cantidad=Decimal("1"),
    ))
    sesion.commit()

    r = cliente().delete(f"/api/v1/catalogos/almacenes/{creado['id']}")
    assert r.status_code == 409


def test_almacen_no_puede_crear_almacenes(cliente, datos):
    """Abrir un local es decisión administrativa, no de operación diaria."""
    r = cliente("almacen").post(
        "/api/v1/catalogos/almacenes", json={"codigo": "ALM-X", "nombre": "Pirata"}
    )
    assert r.status_code == 403


# ═══════════════════════ Ubicaciones ═══════════════════════

def test_listar_ubicaciones_vacio(cliente, datos):
    r = cliente().get("/api/v1/catalogos/ubicaciones")
    assert r.status_code == 200
    assert r.json() == []


def test_crear_ubicacion(cliente, datos):
    r = cliente().post(
        "/api/v1/catalogos/ubicaciones",
        json={"almacen_id": datos.almacen, "codigo_qr": "UB-A01", "zona": "A"},
    )
    assert r.status_code == 201
    assert r.json()["codigo_qr"] == "UB-A01"


def test_no_se_puede_crear_ubicacion_con_almacen_inexistente(cliente, datos):
    """422, no 404: se estandarizó con el chequeo de FK que ya usaban
    despachos.py y productos.py (app/core/crud_factory.py vía
    app/core/consultas.py::asegurar_existe). Antes del refactor este
    endpoint era la única excepción que devolvía 404 para una FK inválida."""
    r = cliente().post(
        "/api/v1/catalogos/ubicaciones", json={"almacen_id": 9999, "codigo_qr": "UB-X"}
    )
    assert r.status_code == 422


def test_no_se_repite_el_codigo_qr(cliente, datos):
    cliente().post(
        "/api/v1/catalogos/ubicaciones", json={"almacen_id": datos.almacen, "codigo_qr": "UB-A01"}
    )
    r = cliente().post(
        "/api/v1/catalogos/ubicaciones", json={"almacen_id": datos.almacen, "codigo_qr": "UB-A01"}
    )
    assert r.status_code == 409


def test_editar_una_ubicacion(cliente, datos):
    creada = cliente().post(
        "/api/v1/catalogos/ubicaciones", json={"almacen_id": datos.almacen, "codigo_qr": "UB-A01"}
    )
    r = cliente().patch(
        f"/api/v1/catalogos/ubicaciones/{creada.json()['id']}",
        json={"almacen_id": datos.almacen, "codigo_qr": "UB-A01", "zona": "B"},
    )
    assert r.status_code == 200
    assert r.json()["zona"] == "B"


# ═══════════════════════ Permisos (RF01 aplicado a RF02) ═══════════════════════

def test_almacen_puede_leer_catalogos(cliente, datos):
    assert cliente("almacen").get("/api/v1/catalogos/especies").status_code == 200
    assert cliente("almacen").get("/api/v1/catalogos/unidades").status_code == 200
    assert cliente("almacen").get("/api/v1/catalogos/almacenes").status_code == 200
    assert cliente("almacen").get("/api/v1/catalogos/ubicaciones").status_code == 200


def test_almacen_no_puede_crear_especies(cliente, datos):
    r = cliente("almacen").post(
        "/api/v1/catalogos/especies", json={"codigo": "X", "nombre": "X"}
    )
    assert r.status_code == 403


def test_gerencia_no_puede_borrar_unidades(cliente, datos):
    creada = cliente().post(
        "/api/v1/catalogos/unidades", json={"nombre": "Kilogramo", "abreviatura": "KG"}
    )
    r = cliente("gerencia").delete(f"/api/v1/catalogos/unidades/{creada.json()['id']}")
    assert r.status_code == 403
