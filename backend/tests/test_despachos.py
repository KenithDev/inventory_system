"""Pruebas de despachos.py — RF11.

Cubren la lógica de la aplicación con SQLite en memoria: filtros y paginación
de pedidos, las transiciones de estado (actualizar/cancelar un pedido) y,
sobre todo, que `cumplio_plazo` se calcule correctamente al registrar el
despacho que cierra un pedido — la pieza que alimenta el NCD (RF14).

Un pedido es una cabecera (cliente, fecha límite) con uno o más productos en
`PedidoDetalle`; el despacho cierra el pedido completo de una sola vez, no
producto por producto.

El filtro `fuera_de_plazo` compara contra la fecha real del sistema (no una
constante), así que las fechas límite de los pedidos de prueba se calculan a
partir de `date.today()`.
"""
from datetime import date, timedelta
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
    Base,
    Cliente,
    Despacho,
    Especie,
    Familia,
    Pedido,
    PedidoDetalle,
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
    Producto.__table__,
    Cliente.__table__,
    Pedido.__table__,
    PedidoDetalle.__table__,
    Despacho.__table__,
    # Registrar un despacho genera una alerta DESPACHO_REALIZADO (RF11).
    Alerta.__table__,
]

HOY = date.today()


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
    cli = Cliente(ruc="20123456789", razon_social="Pesquera del Sur", activo=True)
    sesion.add_all([fam, esp, uni, cli])
    sesion.flush()

    producto = Producto(
        codigo_sku="FIL-C", nombre="Filete de caballa", familia_id=fam.id, especie_id=esp.id,
        unidad_id=uni.id, stock_minimo=Decimal("100"), stock_maximo=Decimal("1000"),
        lead_time_dias=14, nivel_servicio=Decimal("0.95"), activo=True,
    )
    otro_producto = Producto(
        codigo_sku="FIL-B", nombre="Filete de bonito", familia_id=fam.id, especie_id=esp.id,
        unidad_id=uni.id, stock_minimo=Decimal("10"), stock_maximo=Decimal("100"),
        lead_time_dias=7, nivel_servicio=Decimal("0.95"), activo=True,
    )
    sesion.add_all([producto, otro_producto])
    sesion.flush()

    vigente = Pedido(
        cliente_id=cli.id, fecha_limite=HOY + timedelta(days=10), estado="PENDIENTE",
        creado_por=1,
        detalles=[PedidoDetalle(producto_id=producto.id, cantidad=Decimal("50"))],
    )
    vencido = Pedido(
        cliente_id=cli.id, fecha_limite=HOY - timedelta(days=3), estado="PENDIENTE",
        creado_por=1,
        detalles=[PedidoDetalle(producto_id=producto.id, cantidad=Decimal("30"))],
    )
    cancelado = Pedido(
        cliente_id=cli.id, fecha_limite=HOY - timedelta(days=1), estado="CANCELADO",
        creado_por=1,
        detalles=[PedidoDetalle(producto_id=producto.id, cantidad=Decimal("10"))],
    )
    sesion.add_all([vigente, vencido, cancelado])
    sesion.commit()

    return SimpleNamespace(
        cliente=cli.id, producto=producto.id, otro_producto=otro_producto.id,
        vigente=vigente.id, vencido=vencido.id, cancelado=cancelado.id,
    )


@pytest.fixture
def cliente(sesion):
    app.dependency_overrides[get_db] = lambda: sesion

    # Despachos ya no es de almacén: es de administrador. El valor por
    # defecto pasa a "administrador" para que las pruebas de lógica de
    # negocio no dependan de un rol que perdió el acceso.
    def como(rol: str = "administrador") -> TestClient:
        app.dependency_overrides[usuario_actual] = lambda: usuario(rol)
        return TestClient(app)

    yield como
    app.dependency_overrides.clear()


def _pedido_crear(datos, items, **extra):
    return {
        "cliente_id": datos.cliente,
        "fecha_limite": str(HOY + timedelta(days=7)),
        "items": items,
        **extra,
    }


# ═══════════════════════ GET /pedidos ═══════════════════════

def test_lista_todos_sin_filtro(cliente, datos):
    r = cliente().get("/api/v1/pedidos")
    assert r.status_code == 200
    cuerpo = r.json()
    assert cuerpo["total"] == 3
    assert {i["id"] for i in cuerpo["items"]} == {datos.vigente, datos.vencido, datos.cancelado}


def test_filtra_por_estado_pendiente(cliente, datos):
    r = cliente().get("/api/v1/pedidos", params={"estado": "PENDIENTE"})
    assert r.status_code == 200
    cuerpo = r.json()
    assert cuerpo["total"] == 2
    assert {i["id"] for i in cuerpo["items"]} == {datos.vigente, datos.vencido}


def test_estado_invalido_devuelve_422(cliente, datos):
    r = cliente().get("/api/v1/pedidos", params={"estado": "NO_EXISTE"})
    assert r.status_code == 422


def test_filtra_fuera_de_plazo(cliente, datos):
    r = cliente().get("/api/v1/pedidos", params={"fuera_de_plazo": True})
    assert r.status_code == 200
    cuerpo = r.json()
    assert cuerpo["total"] == 1
    assert cuerpo["items"][0]["id"] == datos.vencido


def test_marca_fuera_de_plazo_en_cada_item(cliente, datos):
    r = cliente().get("/api/v1/pedidos", params={"estado": "PENDIENTE"})
    items = {i["id"]: i for i in r.json()["items"]}
    assert items[datos.vigente]["fuera_de_plazo"] is False
    assert items[datos.vencido]["fuera_de_plazo"] is True


def test_pedido_incluye_los_productos_y_el_cliente(cliente, datos):
    r = cliente().get(f"/api/v1/pedidos/{datos.vigente}")
    assert r.status_code == 200
    cuerpo = r.json()
    assert cuerpo["cliente"] == "Pesquera del Sur"
    assert cuerpo["fecha_real"] is None
    assert cuerpo["cumplio_plazo"] is None
    assert cuerpo["items"] == [
        {"producto_id": datos.producto, "codigo_sku": "FIL-C", "producto": "Filete de caballa",
         "cantidad": "50.00"},
    ]


def test_filtra_por_producto_dentro_del_pedido(cliente, datos):
    cliente().post("/api/v1/pedidos", json=_pedido_crear(datos, [
        {"producto_id": datos.otro_producto, "cantidad": "5"},
    ]))
    r = cliente().get("/api/v1/pedidos", params={"producto_id": datos.producto})
    assert r.status_code == 200
    cuerpo = r.json()
    assert {i["id"] for i in cuerpo["items"]} == {datos.vigente, datos.vencido, datos.cancelado}


def test_ver_pedido_inexistente_devuelve_404(cliente, datos):
    r = cliente().get("/api/v1/pedidos/9999")
    assert r.status_code == 404


# ═══════════════════════ POST /pedidos ═══════════════════════

def test_crea_pedido_con_un_producto(cliente, datos):
    r = cliente().post("/api/v1/pedidos", json=_pedido_crear(datos, [
        {"producto_id": datos.producto, "cantidad": "25"},
    ]))
    assert r.status_code == 201
    cuerpo = r.json()
    assert cuerpo["estado"] == "PENDIENTE"
    assert cuerpo["creado_por_nombre"] == "Usuario almacen"
    assert len(cuerpo["items"]) == 1
    assert cuerpo["items"][0]["cantidad"] == "25.00"


def test_crea_pedido_con_varios_productos(cliente, datos, sesion):
    r = cliente().post("/api/v1/pedidos", json=_pedido_crear(datos, [
        {"producto_id": datos.producto, "cantidad": "25"},
        {"producto_id": datos.otro_producto, "cantidad": "40"},
    ], observacion="Entrega en almacén central"))
    assert r.status_code == 201
    cuerpo = r.json()
    assert cuerpo["observacion"] == "Entrega en almacén central"
    assert [i["producto_id"] for i in cuerpo["items"]] == [datos.producto, datos.otro_producto]
    assert {i["codigo_sku"] for i in cuerpo["items"]} == {"FIL-C", "FIL-B"}
    # Un solo pedido nuevo (además de los 3 del fixture), no uno por producto.
    assert sesion.query(Pedido).count() == 4


def test_crear_pedido_con_producto_repetido_devuelve_422(cliente, datos, sesion):
    r = cliente().post("/api/v1/pedidos", json=_pedido_crear(datos, [
        {"producto_id": datos.producto, "cantidad": "5"},
        {"producto_id": datos.producto, "cantidad": "7"},
    ]))
    assert r.status_code == 422
    assert sesion.query(Pedido).count() == 3


def test_crear_pedido_con_producto_inexistente_no_crea_nada(cliente, datos, sesion):
    r = cliente().post("/api/v1/pedidos", json=_pedido_crear(datos, [
        {"producto_id": datos.producto, "cantidad": "5"},
        {"producto_id": 9999, "cantidad": "7"},
    ]))
    assert r.status_code == 422
    assert sesion.query(Pedido).count() == 3
    assert sesion.query(PedidoDetalle).count() == 3


def test_crear_pedido_cliente_inexistente_devuelve_422(cliente, datos):
    cuerpo = _pedido_crear(datos, [{"producto_id": datos.producto, "cantidad": "25"}])
    cuerpo["cliente_id"] = 9999
    r = cliente().post("/api/v1/pedidos", json=cuerpo)
    assert r.status_code == 422


def test_crear_pedido_sin_items_devuelve_422(cliente, datos):
    r = cliente().post("/api/v1/pedidos", json=_pedido_crear(datos, []))
    assert r.status_code == 422


def test_crear_pedido_cantidad_invalida_devuelve_422(cliente, datos):
    r = cliente().post("/api/v1/pedidos", json=_pedido_crear(datos, [
        {"producto_id": datos.producto, "cantidad": "0"},
    ]))
    assert r.status_code == 422


def test_crear_pedido_sin_rol_administrador_devuelve_403(cliente, datos):
    r = cliente("almacen").post("/api/v1/pedidos", json=_pedido_crear(datos, [
        {"producto_id": datos.producto, "cantidad": "5"},
    ]))
    assert r.status_code == 403


# ═══════════════════════ PATCH /pedidos/{id} ═══════════════════════

def test_actualiza_pedido_pendiente(cliente, datos):
    nueva_fecha = str(HOY + timedelta(days=20))
    r = cliente().patch(f"/api/v1/pedidos/{datos.vigente}", json={"fecha_limite": nueva_fecha})
    assert r.status_code == 200
    assert r.json()["fecha_limite"] == nueva_fecha


def test_actualizar_sin_campos_devuelve_422(cliente, datos):
    r = cliente().patch(f"/api/v1/pedidos/{datos.vigente}", json={})
    assert r.status_code == 422


def test_actualizar_pedido_no_pendiente_devuelve_409(cliente, datos):
    r = cliente().patch(f"/api/v1/pedidos/{datos.cancelado}", json={"observacion": "urgente"})
    assert r.status_code == 409


def test_actualizar_pedido_inexistente_devuelve_404(cliente, datos):
    r = cliente().patch("/api/v1/pedidos/9999", json={"observacion": "urgente"})
    assert r.status_code == 404


# ═══════════════════════ PATCH /pedidos/{id}/cancelar ═══════════════════════

def test_cancela_pedido_pendiente(cliente, datos):
    r = cliente().patch(f"/api/v1/pedidos/{datos.vigente}/cancelar")
    assert r.status_code == 200
    assert r.json()["estado"] == "CANCELADO"


def test_cancelar_pedido_ya_cancelado_devuelve_409(cliente, datos):
    r = cliente().patch(f"/api/v1/pedidos/{datos.cancelado}/cancelar")
    assert r.status_code == 409


def test_cancelar_pedido_inexistente_devuelve_404(cliente, datos):
    r = cliente().patch("/api/v1/pedidos/9999/cancelar")
    assert r.status_code == 404


# ═══════════════════════ POST /despachos ═══════════════════════

def test_registra_despacho_a_tiempo_marca_cumplio_plazo(cliente, datos, sesion):
    fecha_limite = str(HOY + timedelta(days=10))  # coincide con datos.vigente
    r = cliente().post("/api/v1/despachos", json={
        "pedido_id": datos.vigente,
        "fecha_real": f"{fecha_limite}T09:00:00Z",
    })
    assert r.status_code == 201
    cuerpo = r.json()
    assert cuerpo["cumplio_plazo"] is True
    assert len(cuerpo["items"]) == 1

    pedido = cliente().get(f"/api/v1/pedidos/{datos.vigente}").json()
    assert pedido["estado"] == "DESPACHADO"
    assert pedido["cumplio_plazo"] is True

    # Despachar no toca el stock: no genera ni requiere ningún movimiento.
    # Sí deja una alerta DESPACHO_REALIZADO, para el panel y el push (RF11).
    alerta = sesion.query(Alerta).filter_by(pedido_id=datos.vigente).one()
    assert alerta.tipo == "DESPACHO_REALIZADO"
    assert alerta.nivel == "BAJA"


def test_registra_despacho_de_varios_productos_a_la_vez(cliente, datos, sesion):
    creado = cliente().post("/api/v1/pedidos", json=_pedido_crear(datos, [
        {"producto_id": datos.producto, "cantidad": "25"},
        {"producto_id": datos.otro_producto, "cantidad": "40"},
    ])).json()

    r = cliente().post("/api/v1/despachos", json={"pedido_id": creado["id"]})
    assert r.status_code == 201
    cuerpo = r.json()
    assert len(cuerpo["items"]) == 2
    assert {i["producto_id"] for i in cuerpo["items"]} == {datos.producto, datos.otro_producto}

    pedido = cliente().get(f"/api/v1/pedidos/{creado['id']}").json()
    assert pedido["estado"] == "DESPACHADO"


def test_registra_despacho_fuera_de_plazo_marca_incumplimiento(cliente, datos, sesion):
    r = cliente().post("/api/v1/despachos", json={"pedido_id": datos.vencido})
    assert r.status_code == 201
    assert r.json()["cumplio_plazo"] is False

    alerta = sesion.query(Alerta).filter_by(pedido_id=datos.vencido).one()
    assert alerta.tipo == "DESPACHO_REALIZADO"
    assert alerta.nivel == "MEDIA"


def test_registrar_despacho_sin_fecha_real_usa_el_momento_actual(cliente, datos):
    r = cliente().post("/api/v1/despachos", json={"pedido_id": datos.vigente})
    assert r.status_code == 201
    assert r.json()["fecha_real"] is not None


def test_despachar_pedido_ya_cerrado_devuelve_409(cliente, datos):
    cliente().post("/api/v1/despachos", json={"pedido_id": datos.vigente})
    r = cliente().post("/api/v1/despachos", json={"pedido_id": datos.vigente})
    assert r.status_code == 409


def test_despachar_pedido_cancelado_devuelve_409(cliente, datos):
    r = cliente().post("/api/v1/despachos", json={"pedido_id": datos.cancelado})
    assert r.status_code == 409


def test_despachar_pedido_inexistente_devuelve_404(cliente, datos):
    r = cliente().post("/api/v1/despachos", json={"pedido_id": 9999})
    assert r.status_code == 404


# ═══════════════════════ GET /despachos ═══════════════════════

def test_lista_despachos_filtra_por_cumplio_plazo(cliente, datos):
    cliente().post("/api/v1/despachos", json={
        "pedido_id": datos.vigente,
        "fecha_real": f"{HOY + timedelta(days=10)}T09:00:00Z",
    })
    cliente().post("/api/v1/despachos", json={"pedido_id": datos.vencido})

    r = cliente().get("/api/v1/despachos", params={"cumplio_plazo": False})
    assert r.status_code == 200
    cuerpo = r.json()
    assert cuerpo["total"] == 1
    assert cuerpo["items"][0]["pedido_id"] == datos.vencido


# ═══════════════════════ GET /clientes ═══════════════════════
# El CRUD completo vive en app/api/v1/clientes.py (ver tests/test_clientes.py);
# aquí solo se confirma que el selector de cliente del pedido sigue viendo el
# cliente de este fixture.

def test_lista_clientes(cliente, datos):
    r = cliente().get("/api/v1/clientes")
    assert r.status_code == 200
    cuerpo = r.json()
    assert cuerpo["total"] == 1
    assert cuerpo["items"][0]["razon_social"] == "Pesquera del Sur"
