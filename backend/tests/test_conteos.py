"""Pruebas de conteos.py — RF15.

Cubren la lógica de la aplicación con SQLite en memoria: captura del detalle
por producto (con `cantidad_sistema` tomada de `stock_actual` en el instante
de la captura), y el cierre que calcula la diferencia y genera el movimiento
de ajuste correspondiente.

Igual que en test_movimientos.py, lo que NO se prueba aquí es que
`stock_actual` refleje el ajuste después del cierre: eso depende del trigger
`fn_actualizar_stock()`, exclusivo de PostgreSQL. Aquí solo se verifica que el
movimiento se inserta con los datos correctos.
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
    Conteo,
    ConteoDetalle,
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
    Conteo.__table__,
    ConteoDetalle.__table__,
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

    ub = Ubicacion(almacen_id=alm.id, codigo_qr="UB-A01", zona="A")
    sesion.add(ub)
    sesion.flush()

    ent_ajuste = TipoMovimiento(
        codigo="ENT_AJUSTE", nombre="Ajuste positivo por conteo físico", naturaleza="+"
    )
    sal_ajuste = TipoMovimiento(
        codigo="SAL_AJUSTE", nombre="Ajuste negativo por conteo físico", naturaleza="-"
    )
    sesion.add_all([ent_ajuste, sal_ajuste])
    sesion.flush()

    # requiere_lote=False: este archivo cubre la lógica de conteo/ajuste en
    # general, no el reparto FEFO de un ajuste (Bloque D) — eso lo cubre
    # tests/test_lotes.py::test_cerrar_conteo_con_diferencia_negativa_reparte_fefo.
    con_stock = Producto(
        codigo_sku="FIL-C", nombre="Filete de caballa", familia_id=fam.id, especie_id=esp.id,
        unidad_id=uni.id, stock_minimo=Decimal("100"), stock_maximo=Decimal("1000"),
        lead_time_dias=14, nivel_servicio=Decimal("0.95"), requiere_lote=False, activo=True,
    )
    sin_stock = Producto(
        codigo_sku="FIL-D", nombre="Filete de dorado", familia_id=fam.id, especie_id=esp.id,
        unidad_id=uni.id, stock_minimo=Decimal("10"), stock_maximo=Decimal("100"),
        lead_time_dias=7, nivel_servicio=Decimal("0.95"), requiere_lote=False, activo=True,
    )
    inactivo = Producto(
        codigo_sku="FIL-X", nombre="Descatalogado", familia_id=fam.id, especie_id=esp.id,
        unidad_id=uni.id, stock_minimo=Decimal("10"), stock_maximo=Decimal("100"),
        lead_time_dias=7, nivel_servicio=Decimal("0.95"), requiere_lote=False, activo=False,
    )
    sesion.add_all([con_stock, sin_stock, inactivo])
    sesion.flush()

    sesion.add(StockActual(producto_id=con_stock.id, ubicacion_id=ub.id, cantidad=Decimal("500")))
    sesion.commit()

    return SimpleNamespace(
        ubicacion=ub.id, con_stock=con_stock.id, sin_stock=sin_stock.id, inactivo=inactivo.id,
        ent_ajuste=ent_ajuste.id, sal_ajuste=sal_ajuste.id,
    )


@pytest.fixture
def cliente(sesion):
    app.dependency_overrides[get_db] = lambda: sesion

    def como(rol: str = "almacen") -> TestClient:
        app.dependency_overrides[usuario_actual] = lambda: usuario(rol)
        return TestClient(app)

    yield como
    app.dependency_overrides.clear()


def crear_conteo(cliente, ubicacion_id: int) -> dict:
    r = cliente().post("/api/v1/conteos", json={"ubicacion_id": ubicacion_id})
    assert r.status_code == 201
    return r.json()


# ═══════════════════════ POST /conteos ═══════════════════════

def test_crea_conteo_abierto(cliente, datos):
    conteo = crear_conteo(cliente, datos.ubicacion)
    assert conteo["estado"] == "ABIERTO"
    assert conteo["ubicacion_id"] == datos.ubicacion
    assert conteo["detalles"] == []


def test_crear_conteo_con_ubicacion_inexistente_da_422(cliente, datos):
    r = cliente().post("/api/v1/conteos", json={"ubicacion_id": 999})
    assert r.status_code == 422


# ═══════════════════════ POST /conteos/{id}/detalle ═══════════════════════

def test_captura_calcula_diferencia_positiva(cliente, datos):
    conteo = crear_conteo(cliente, datos.ubicacion)
    r = cliente().post(
        f"/api/v1/conteos/{conteo['id']}/detalle",
        json={"producto_id": datos.con_stock, "cantidad_fisica": "520"},
    )
    assert r.status_code == 201
    detalle = r.json()
    assert detalle["cantidad_sistema"] == "500.00"
    assert detalle["cantidad_fisica"] == "520.00"
    assert detalle["diferencia"] == "20.00"
    assert detalle["movimiento_id"] is None


def test_captura_calcula_diferencia_negativa(cliente, datos):
    conteo = crear_conteo(cliente, datos.ubicacion)
    r = cliente().post(
        f"/api/v1/conteos/{conteo['id']}/detalle",
        json={"producto_id": datos.con_stock, "cantidad_fisica": "480"},
    )
    assert r.json()["diferencia"] == "-20.00"


def test_producto_sin_fila_en_stock_actual_toma_sistema_como_cero(cliente, datos):
    conteo = crear_conteo(cliente, datos.ubicacion)
    r = cliente().post(
        f"/api/v1/conteos/{conteo['id']}/detalle",
        json={"producto_id": datos.sin_stock, "cantidad_fisica": "5"},
    )
    detalle = r.json()
    assert detalle["cantidad_sistema"] == "0.00"
    assert detalle["diferencia"] == "5.00"


def test_recapturar_el_mismo_producto_actualiza_en_vez_de_duplicar(cliente, datos):
    conteo = crear_conteo(cliente, datos.ubicacion)
    cliente().post(
        f"/api/v1/conteos/{conteo['id']}/detalle",
        json={"producto_id": datos.con_stock, "cantidad_fisica": "510"},
    )
    r = cliente().post(
        f"/api/v1/conteos/{conteo['id']}/detalle",
        json={"producto_id": datos.con_stock, "cantidad_fisica": "500"},
    )
    assert r.json()["diferencia"] == "0.00"

    ver = cliente().get(f"/api/v1/conteos/{conteo['id']}")
    assert len(ver.json()["detalles"]) == 1


def test_capturar_producto_inactivo_da_422(cliente, datos):
    conteo = crear_conteo(cliente, datos.ubicacion)
    r = cliente().post(
        f"/api/v1/conteos/{conteo['id']}/detalle",
        json={"producto_id": datos.inactivo, "cantidad_fisica": "1"},
    )
    assert r.status_code == 422


def test_capturar_en_conteo_cerrado_da_409(cliente, datos):
    conteo = crear_conteo(cliente, datos.ubicacion)
    cliente().post(
        f"/api/v1/conteos/{conteo['id']}/detalle",
        json={"producto_id": datos.con_stock, "cantidad_fisica": "500"},
    )
    cliente().post(f"/api/v1/conteos/{conteo['id']}/cerrar")

    r = cliente().post(
        f"/api/v1/conteos/{conteo['id']}/detalle",
        json={"producto_id": datos.sin_stock, "cantidad_fisica": "1"},
    )
    assert r.status_code == 409


# ═══════════════════════ POST /conteos/{id}/cerrar ═══════════════════════

def test_cerrar_sin_detalles_da_422(cliente, datos):
    conteo = crear_conteo(cliente, datos.ubicacion)
    r = cliente().post(f"/api/v1/conteos/{conteo['id']}/cerrar")
    assert r.status_code == 422


def test_cerrar_genera_ajuste_de_entrada_por_diferencia_positiva(cliente, datos, sesion):
    conteo = crear_conteo(cliente, datos.ubicacion)
    cliente().post(
        f"/api/v1/conteos/{conteo['id']}/detalle",
        json={"producto_id": datos.con_stock, "cantidad_fisica": "530"},
    )

    r = cliente().post(f"/api/v1/conteos/{conteo['id']}/cerrar")
    assert r.status_code == 200
    cuerpo = r.json()
    assert cuerpo["estado"] == "CERRADO"
    assert cuerpo["cerrado_por"] == 1
    assert cuerpo["detalles"][0]["movimiento_id"] is not None

    movimiento = sesion.scalar(select(MovimientoInventario))
    assert movimiento.tipo_movimiento_id == datos.ent_ajuste
    assert movimiento.cantidad == Decimal("30.00")
    assert movimiento.producto_id == datos.con_stock
    assert movimiento.ubicacion_id == datos.ubicacion
    assert movimiento.documento_ref == f"CONTEO-{conteo['id']}"


def test_cerrar_genera_ajuste_de_salida_por_diferencia_negativa(cliente, datos, sesion):
    conteo = crear_conteo(cliente, datos.ubicacion)
    cliente().post(
        f"/api/v1/conteos/{conteo['id']}/detalle",
        json={"producto_id": datos.con_stock, "cantidad_fisica": "470"},
    )
    cliente().post(f"/api/v1/conteos/{conteo['id']}/cerrar")

    movimiento = sesion.scalar(select(MovimientoInventario))
    assert movimiento.tipo_movimiento_id == datos.sal_ajuste
    assert movimiento.cantidad == Decimal("30.00")


def test_diferencia_cero_no_genera_movimiento(cliente, datos, sesion):
    conteo = crear_conteo(cliente, datos.ubicacion)
    cliente().post(
        f"/api/v1/conteos/{conteo['id']}/detalle",
        json={"producto_id": datos.con_stock, "cantidad_fisica": "500"},
    )
    r = cliente().post(f"/api/v1/conteos/{conteo['id']}/cerrar")

    assert r.json()["detalles"][0]["movimiento_id"] is None
    assert sesion.scalar(select(MovimientoInventario)) is None


def test_cierre_parcial_permitido_sin_contar_todo_el_catalogo(cliente, datos):
    """Un conteo cíclico: basta con capturar un solo producto para poder cerrar."""
    conteo = crear_conteo(cliente, datos.ubicacion)
    cliente().post(
        f"/api/v1/conteos/{conteo['id']}/detalle",
        json={"producto_id": datos.con_stock, "cantidad_fisica": "500"},
    )
    r = cliente().post(f"/api/v1/conteos/{conteo['id']}/cerrar")
    assert r.status_code == 200


def test_cerrar_dos_veces_da_409(cliente, datos):
    conteo = crear_conteo(cliente, datos.ubicacion)
    cliente().post(
        f"/api/v1/conteos/{conteo['id']}/detalle",
        json={"producto_id": datos.con_stock, "cantidad_fisica": "500"},
    )
    cliente().post(f"/api/v1/conteos/{conteo['id']}/cerrar")

    r = cliente().post(f"/api/v1/conteos/{conteo['id']}/cerrar")
    assert r.status_code == 409


def test_cerrar_conteo_inexistente_da_404(cliente, datos):
    r = cliente().post("/api/v1/conteos/999/cerrar")
    assert r.status_code == 404


# ═══════════ Unidades sueltas (cajas ya abiertas) ═══════════

def _con_sueltas(sesion, producto_id: int, unidades: int) -> None:
    """Simula una caja ya abierta de ese producto."""
    fila = sesion.scalars(
        select(StockActual).where(StockActual.producto_id == producto_id)
    ).one()
    fila.unidades_sueltas = unidades
    sesion.commit()


def test_captura_las_unidades_sueltas_del_sistema(cliente, sesion, datos):
    """El conteo lee las dos existencias: cajas cerradas y latas sueltas."""
    _con_sueltas(sesion, datos.con_stock, 30)
    conteo = crear_conteo(cliente, datos.ubicacion)

    r = cliente().post(
        f"/api/v1/conteos/{conteo['id']}/detalle",
        json={
            "producto_id": datos.con_stock,
            "cantidad_fisica": "500",
            "unidades_fisicas": 28,
        },
    )
    detalle = r.json()

    assert detalle["unidades_sistema"] == 30
    assert detalle["unidades_fisicas"] == 28
    assert detalle["diferencia_unidades"] == -2  # faltan dos latas
    assert detalle["diferencia"] == "0.00"  # las cajas cuadran


def test_el_cierre_ajusta_las_latas_que_faltan(cliente, sesion, datos):
    """Regresión: sin esto, una merma de unidades sueltas era invisible y el
    inventario quedaba descuadrado para siempre."""
    _con_sueltas(sesion, datos.con_stock, 30)
    conteo = crear_conteo(cliente, datos.ubicacion)
    cliente().post(
        f"/api/v1/conteos/{conteo['id']}/detalle",
        json={
            "producto_id": datos.con_stock,
            "cantidad_fisica": "500",
            "unidades_fisicas": 28,
        },
    )

    assert cliente().post(f"/api/v1/conteos/{conteo['id']}/cerrar").status_code == 200

    movimiento = sesion.scalars(
        select(MovimientoInventario).where(MovimientoInventario.unidades > 0)
    ).one()
    assert movimiento.cantidad == Decimal("0")
    assert movimiento.unidades == 2
    assert movimiento.tipo_movimiento_id == datos.sal_ajuste


def test_una_linea_que_cuadra_del_todo_no_genera_ajustes(cliente, sesion, datos):
    conteo = crear_conteo(cliente, datos.ubicacion)
    cliente().post(
        f"/api/v1/conteos/{conteo['id']}/detalle",
        json={"producto_id": datos.con_stock, "cantidad_fisica": "500"},
    )
    cliente().post(f"/api/v1/conteos/{conteo['id']}/cerrar")

    assert sesion.scalars(select(MovimientoInventario)).all() == []


def test_listar_conteos_con_detalles_no_revienta(cliente, datos):
    """Regresión: la lista usa joinedload de la colección de detalles, y sin
    `unique()` SQLAlchemy se niega a devolver el resultado. Daba 500 en cuanto
    un conteo tenía al menos un producto capturado."""
    conteo = crear_conteo(cliente, datos.ubicacion)
    cliente().post(
        f"/api/v1/conteos/{conteo['id']}/detalle",
        json={"producto_id": datos.con_stock, "cantidad_fisica": "500"},
    )

    r = cliente().get("/api/v1/conteos")

    assert r.status_code == 200
    cuerpo = r.json()
    assert cuerpo["total"] == 1
    # Un solo conteo, no uno por cada detalle.
    assert len(cuerpo["items"]) == 1
    assert len(cuerpo["items"][0]["detalles"]) == 1
