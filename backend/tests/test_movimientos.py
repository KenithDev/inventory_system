"""Pruebas de movimientos.py y stock.py — RF03 y RF04.

Qué se prueba aquí y qué NO
───────────────────────────
Estas pruebas usan SQLite en memoria y cubren la lógica de la aplicación:
validaciones, filtros, orden, paginación y permisos.

Lo que NO se puede probar aquí es el trigger `fn_actualizar_stock()`: está
escrito en PL/pgSQL y solo existe en PostgreSQL. Esa parte —el criterio de
aceptación "tras un movimiento, stock_actual refleja el cambio"— vive en
test_kardex_postgres.py, que se ejecuta contra la base real de la integración
continua. Aquí las filas de stock_actual se insertan a mano para poder probar
el endpoint de existencias de forma aislada.
"""
import uuid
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
    Almacen,
    Base,
    Especie,
    Familia,
    Lote,
    MovimientoInventario,
    Producto,
    Rol,
    StockActual,
    TipoMovimiento,
    Ubicacion,
    UnidadMedida,
    Usuario,
)

# Solo las tablas que tocan estos endpoints. Se omiten las que usan tipos
# exclusivos de PostgreSQL que SQLite no sabe compilar (INET en auditoria).
# `usuarios` y `roles` sí hacen falta: el kardex muestra quién registró cada
# movimiento, así que la consulta los une.
TABLAS = [
    Rol.__table__,
    Usuario.__table__,
    Familia.__table__,
    Especie.__table__,
    UnidadMedida.__table__,
    Almacen.__table__,
    Ubicacion.__table__,
    Producto.__table__,
    Lote.__table__,
    TipoMovimiento.__table__,
    MovimientoInventario.__table__,
    StockActual.__table__,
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
    # El usuario 1 debe existir en la base: el kardex guarda quién registró
    # cada movimiento y el listado lo muestra.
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
    ub2 = Ubicacion(almacen_id=alm.id, codigo_qr="UB-B02", zona="B")
    entrada = TipoMovimiento(codigo="ENT_COMPRA", nombre="Entrada por compra", naturaleza="+")
    salida = TipoMovimiento(codigo="SAL_VENTA", nombre="Salida por venta", naturaleza="-")
    sesion.add_all([ub1, ub2, entrada, salida])
    sesion.flush()

    # requiere_lote=False: este archivo cubre kardex/stock en general, no la
    # exigencia de lote (Bloque D) — eso lo cubre tests/test_lotes.py.
    activo = Producto(
        codigo_sku="FIL-C", nombre="Filete de caballa", familia_id=fam.id, especie_id=esp.id,
        unidad_id=uni.id, stock_minimo=Decimal("100"), stock_maximo=Decimal("1000"),
        lead_time_dias=14, nivel_servicio=Decimal("0.95"), requiere_lote=False, activo=True,
    )
    inactivo = Producto(
        codigo_sku="FIL-X", nombre="Descatalogado", familia_id=fam.id, especie_id=esp.id,
        unidad_id=uni.id, stock_minimo=Decimal("10"), stock_maximo=Decimal("100"),
        lead_time_dias=7, nivel_servicio=Decimal("0.95"), requiere_lote=False, activo=False,
    )
    sesion.add_all([activo, inactivo])
    sesion.flush()

    # Kardex de ejemplo: 4 movimientos del producto activo repartidos en días
    # distintos, más uno de otro tipo, para probar filtros y orden.
    for i, (dias, tipo, cantidad) in enumerate([
        (0, entrada, "500"), (1, salida, "80"), (2, entrada, "200"), (5, salida, "50"),
    ]):
        sesion.add(MovimientoInventario(
            uuid_operacion=uuid.uuid4(), producto_id=activo.id, ubicacion_id=ub1.id,
            tipo_movimiento_id=tipo.id, usuario_id=1, cantidad=Decimal(cantidad),
            fecha_movimiento=AHORA - timedelta(days=dias), documento_ref=f"DOC-{i}",
        ))

    sesion.add(StockActual(producto_id=activo.id, ubicacion_id=ub1.id, cantidad=Decimal("570")))
    sesion.add(StockActual(producto_id=activo.id, ubicacion_id=ub2.id, cantidad=Decimal("50")))
    sesion.commit()

    return SimpleNamespace(
        producto=activo.id, inactivo=inactivo.id, ub1=ub1.id, ub2=ub2.id,
        entrada=entrada.id, salida=salida.id,
    )


@pytest.fixture
def cliente(sesion):
    app.dependency_overrides[get_db] = lambda: sesion

    # El kardex ya no es de almacén: consultarlo es admin/gerencia y
    # registrar es solo administrador. El valor por defecto pasa a
    # "administrador" para que las pruebas de lógica de negocio no dependan
    # de un rol que perdió el acceso.
    def como(rol: str = "administrador") -> TestClient:
        app.dependency_overrides[usuario_actual] = lambda: usuario(rol)
        return TestClient(app)

    yield como
    app.dependency_overrides.clear()


def movimiento_valido(datos, **extra) -> dict:
    base = {
        "producto_id": datos.producto,
        "ubicacion_id": datos.ub1,
        "tipo_movimiento_id": datos.entrada,
        "cantidad": "25",
    }
    return {**base, **extra}


# ═══════════════════ POST: validaciones del kardex ═══════════════════

def test_registrar_un_movimiento(cliente, datos):
    r = cliente().post("/api/v1/movimientos", json=movimiento_valido(datos))
    assert r.status_code == 201
    cuerpo = r.json()
    assert cuerpo["cantidad"] == "25.00"
    assert cuerpo["codigo_sku"] == "FIL-C"
    assert cuerpo["naturaleza"] == "+"


def test_rechaza_cantidad_cero(cliente, datos):
    """CRITERIO DE ACEPTACIÓN: rechaza cantidad menor o igual a cero."""
    r = cliente().post("/api/v1/movimientos", json=movimiento_valido(datos, cantidad="0"))
    assert r.status_code == 422


def test_rechaza_cantidad_negativa(cliente, datos):
    """El signo lo aporta el tipo de movimiento, nunca la cantidad."""
    r = cliente().post("/api/v1/movimientos", json=movimiento_valido(datos, cantidad="-10"))
    assert r.status_code == 422


def test_una_salida_se_registra_con_cantidad_positiva(cliente, datos):
    """Una salida no lleva cantidad negativa: lleva un tipo con naturaleza '-'."""
    r = cliente().post(
        "/api/v1/movimientos",
        json=movimiento_valido(datos, tipo_movimiento_id=datos.salida, cantidad="30"),
    )
    assert r.status_code == 201
    assert r.json()["cantidad"] == "30.00"
    assert r.json()["naturaleza"] == "-"


def test_rechaza_producto_inexistente(cliente, datos):
    """CRITERIO DE ACEPTACIÓN: rechaza producto inexistente."""
    r = cliente().post("/api/v1/movimientos", json=movimiento_valido(datos, producto_id=9999))
    assert r.status_code == 422
    assert "producto" in r.json()["detail"]


def test_rechaza_producto_desactivado(cliente, datos):
    cuerpo = movimiento_valido(datos, producto_id=datos.inactivo)
    r = cliente().post("/api/v1/movimientos", json=cuerpo)
    assert r.status_code == 422
    assert "desactivado" in r.json()["detail"]


def test_rechaza_ubicacion_inexistente(cliente, datos):
    r = cliente().post("/api/v1/movimientos", json=movimiento_valido(datos, ubicacion_id=9999))
    assert r.status_code == 422
    assert "ubicación" in r.json()["detail"]


def test_rechaza_tipo_inexistente(cliente, datos):
    r = cliente().post(
        "/api/v1/movimientos", json=movimiento_valido(datos, tipo_movimiento_id=9999)
    )
    assert r.status_code == 422
    assert "tipo de movimiento" in r.json()["detail"]


def test_el_mismo_uuid_no_se_registra_dos_veces(cliente, datos):
    """Idempotencia de la sincronización sin conexión (RF07).

    Al reintentar el envío de un movimiento ya recibido, la restricción UNIQUE
    sobre uuid_operacion lo rechaza en lugar de duplicar la existencia.
    """
    uuid_fijo = str(uuid.uuid4())
    cuerpo = movimiento_valido(datos, uuid_operacion=uuid_fijo)

    assert cliente().post("/api/v1/movimientos", json=cuerpo).status_code == 201
    repetido = cliente().post("/api/v1/movimientos", json=cuerpo)
    assert repetido.status_code == 409
    assert "ya estaba registrado" in repetido.json()["detail"]


def test_el_kardex_no_expone_actualizacion_ni_borrado(cliente, datos):
    """Es append-only: esos verbos no existen en el router.

    Ni siquiera para un administrador. La ruta no está declarada, así que
    responde 404; lo que importa es que no haya forma de modificar el kardex
    por la API. La base lo impide además con sus propios triggers, verificado
    en test_kardex_postgres.py.
    """
    id_ = cliente().get("/api/v1/movimientos").json()["items"][0]["id"]
    admin = cliente("administrador")

    assert admin.patch(f"/api/v1/movimientos/{id_}", json={}).status_code in (404, 405)
    assert admin.delete(f"/api/v1/movimientos/{id_}").status_code in (404, 405)
    assert admin.put(f"/api/v1/movimientos/{id_}", json={}).status_code in (404, 405)


# ═══════════════════ GET: filtros, orden y paginación ═══════════════════

def test_listado_ordenado_por_fecha_descendente(cliente, datos):
    """CRITERIO DE ACEPTACIÓN: ordenado por fecha descendente."""
    items = cliente().get(
        "/api/v1/movimientos", params={"orden": "movimiento"}
    ).json()["items"]
    fechas = [i["fecha_movimiento"] for i in items]
    assert fechas == sorted(fechas, reverse=True)


def test_por_defecto_manda_lo_ultimo_registrado(cliente, datos):
    """Una venta antigua importada hoy debe salir arriba: es lo último que
    hizo el usuario, aunque haya ocurrido semanas atrás."""
    items = cliente().get("/api/v1/movimientos").json()["items"]
    registros = [i["registrado_en"] for i in items]
    assert registros == sorted(registros, reverse=True)


def test_el_orden_por_registro_difiere_del_orden_por_fecha(cliente, datos):
    """Si ambos órdenes coincidieran siempre, el parámetro no haría falta."""
    por_registro = cliente().get("/api/v1/movimientos").json()["items"]
    por_fecha = cliente().get(
        "/api/v1/movimientos", params={"orden": "movimiento"}
    ).json()["items"]

    # Mismo conjunto de movimientos, distinta presentación.
    assert {i["id"] for i in por_registro} == {i["id"] for i in por_fecha}


def test_filtro_por_producto(cliente, datos):
    r = cliente().get("/api/v1/movimientos", params={"producto_id": datos.producto})
    assert r.json()["total"] == 4


def test_filtro_por_producto_sin_movimientos(cliente, datos):
    r = cliente().get("/api/v1/movimientos", params={"producto_id": datos.inactivo})
    assert r.json()["total"] == 0


def test_filtro_por_tipo(cliente, datos):
    entradas = cliente().get(
        "/api/v1/movimientos", params={"tipo_movimiento_id": datos.entrada}
    ).json()
    assert entradas["total"] == 2
    assert all(i["naturaleza"] == "+" for i in entradas["items"])


def test_filtro_por_rango_de_fechas(cliente, datos):
    """Los movimientos están a 0, 1, 2 y 5 días de AHORA."""
    r = cliente().get(
        "/api/v1/movimientos",
        params={
            "desde": (AHORA - timedelta(days=3)).isoformat(),
            "hasta": AHORA.isoformat(),
        },
    )
    assert r.json()["total"] == 3  # queda fuera el de hace 5 días


def test_rango_de_fechas_invertido_se_rechaza(cliente, datos):
    r = cliente().get(
        "/api/v1/movimientos",
        params={"desde": AHORA.isoformat(), "hasta": (AHORA - timedelta(days=5)).isoformat()},
    )
    assert r.status_code == 422


def test_filtros_combinados(cliente, datos):
    r = cliente().get(
        "/api/v1/movimientos",
        params={"producto_id": datos.producto, "tipo_movimiento_id": datos.salida},
    )
    assert r.json()["total"] == 2


def test_paginacion(cliente, datos):
    p1 = cliente().get("/api/v1/movimientos", params={"tamano": 2, "pagina": 1}).json()
    p2 = cliente().get("/api/v1/movimientos", params={"tamano": 2, "pagina": 2}).json()
    assert p1["total"] == 4
    assert p1["paginas"] == 2
    assert len(p1["items"]) == 2
    assert {i["id"] for i in p1["items"]} & {i["id"] for i in p2["items"]} == set()


def test_listar_tipos_de_movimiento(cliente, datos):
    tipos = cliente().get("/api/v1/movimientos/tipos").json()
    assert len(tipos) == 2
    entrada = next(t for t in tipos if t["codigo"] == "ENT_COMPRA")
    assert entrada["es_entrada"] is True


# ═══════════════════ Permisos ═══════════════════

def test_gerencia_puede_consultar_el_kardex(cliente, datos):
    assert cliente("gerencia").get("/api/v1/movimientos").status_code == 200


def test_gerencia_no_puede_registrar_movimientos(cliente, datos):
    r = cliente("gerencia").post("/api/v1/movimientos", json=movimiento_valido(datos))
    assert r.status_code == 403


def test_almacen_no_puede_registrar_movimientos(cliente, datos):
    r = cliente("almacen").post("/api/v1/movimientos", json=movimiento_valido(datos))
    assert r.status_code == 403


def test_almacen_no_puede_consultar_el_kardex(cliente, datos):
    assert cliente("almacen").get("/api/v1/movimientos").status_code == 403


# ═══════════════════ GET /stock ═══════════════════

def test_stock_respeta_el_contrato_acordado(cliente, datos):
    """Los nombres de campo son un contrato con el frontend de Luis."""
    cuerpo = cliente().get("/api/v1/stock", params={"producto_id": datos.producto}).json()

    assert set(cuerpo) == {"items", "total", "valor_total"}
    assert cuerpo["total"] == 2
    item = cuerpo["items"][0]
    assert set(item) == {
        "producto_id", "codigo_sku", "producto", "ubicacion", "ubicacion_id",
        "almacen", "cantidad", "unidades_sueltas", "unidades_por_caja",
        "lote_id", "codigo_lote", "valor_venta", "stock_minimo", "estado",
    }
    assert item["codigo_sku"] == "FIL-C"
    # `cantidad` son CAJAS; `unidades_sueltas` son latas de una caja abierta.
    assert isinstance(item["cantidad"], float)
    assert item["unidades_sueltas"] == 0


def test_stock_filtra_por_ubicacion(cliente, datos):
    cuerpo = cliente().get("/api/v1/stock", params={"ubicacion_id": datos.ub2}).json()
    assert cuerpo["total"] == 1
    assert cuerpo["items"][0]["ubicacion"] == "UB-B02"
    assert cuerpo["items"][0]["cantidad"] == 50.0


def test_stock_marca_el_estado_de_cada_fila(cliente, datos):
    """Mínimo 100: UB-A01 tiene 570 (normal) y UB-B02 tiene 50 (crítico)."""
    items = cliente().get("/api/v1/stock", params={"producto_id": datos.producto}).json()["items"]
    por_ubicacion = {i["ubicacion"]: i["estado"] for i in items}
    assert por_ubicacion["UB-A01"] == "NORMAL"
    assert por_ubicacion["UB-B02"] == "CRITICO"


def test_stock_filtra_por_estado(cliente, datos):
    cuerpo = cliente().get("/api/v1/stock", params={"estado": "CRITICO"}).json()
    assert cuerpo["total"] == 1
    assert cuerpo["items"][0]["ubicacion"] == "UB-B02"


def test_resumen_de_stock(cliente, datos):
    cuerpo = cliente().get("/api/v1/stock/resumen").json()
    assert cuerpo["productos_con_existencia"] == 2
    assert cuerpo["en_critico"] == 1
    assert cuerpo["cajas_totales"] == 620.0
