"""Pruebas de pedidos_alertas.py — alertas de despacho (RF11).

Cubren la generación de alertas para pedidos por vencer o vencidos, y la
alerta que confirma el despacho. No tocan stock ni movimientos: un despacho
nunca mueve inventario, solo cierra el pedido.
"""
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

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
from app.services.despachos import registrar_despacho
from app.services.pedidos_alertas import (
    DIAS_AVISO_PROXIMO,
    generar_alerta_despacho_realizado,
    generar_alertas_pedidos,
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
    Alerta.__table__,
]

HOY = date(2026, 9, 20)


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


def _crear_pedido(sesion, cliente_id, producto_id, fecha_limite) -> int:
    pedido = Pedido(
        cliente_id=cliente_id, fecha_limite=fecha_limite, estado="PENDIENTE", creado_por=1,
        detalles=[PedidoDetalle(producto_id=producto_id, cantidad=Decimal("10"))],
    )
    sesion.add(pedido)
    sesion.commit()
    return pedido.id


@pytest.fixture
def datos(sesion):
    rol = Rol(id=1, nombre="administrador", descripcion="Admin")
    sesion.add(rol)
    sesion.flush()
    sesion.add(Usuario(
        id=1, rol_id=rol.id, username="admin", email="admin@x.pe",
        password_hash="x", nombres="Admin", activo=True,
    ))

    fam = Familia(codigo="FIL", nombre="FILETE")
    esp = Especie(codigo="CAB", nombre="Caballa")
    uni = UnidadMedida(nombre="Caja", abreviatura="CJA")
    cli = Cliente(ruc="20123456789", razon_social="Pesquera del Sur", activo=True)
    sesion.add_all([fam, esp, uni, cli])
    sesion.flush()

    producto = Producto(
        codigo_sku="FIL-C", nombre="Filete de caballa", familia_id=fam.id, especie_id=esp.id,
        unidad_id=uni.id, stock_minimo=Decimal("100"), activo=True,
    )
    sesion.add(producto)
    sesion.flush()
    sesion.commit()

    return SimpleNamespace(cliente=cli.id, producto=producto.id)


def test_genera_alerta_de_proximo_a_vencer(sesion, datos):
    pedido_id = _crear_pedido(
        sesion, datos.cliente, datos.producto, HOY + timedelta(days=DIAS_AVISO_PROXIMO)
    )

    creadas = generar_alertas_pedidos(sesion, hoy=HOY)
    sesion.commit()

    assert creadas == 1
    alerta = sesion.query(Alerta).filter_by(pedido_id=pedido_id).one()
    assert alerta.tipo == "DESPACHO_PROXIMO"
    assert alerta.estado == "PENDIENTE"


def test_no_avisa_de_un_pedido_que_vence_lejos(sesion, datos):
    _crear_pedido(sesion, datos.cliente, datos.producto, HOY + timedelta(days=10))

    creadas = generar_alertas_pedidos(sesion, hoy=HOY)
    sesion.commit()

    assert creadas == 0


def test_no_duplica_la_alerta_de_proximo_a_vencer(sesion, datos):
    _crear_pedido(sesion, datos.cliente, datos.producto, HOY + timedelta(days=1))

    generar_alertas_pedidos(sesion, hoy=HOY)
    creadas_segunda_corrida = generar_alertas_pedidos(sesion, hoy=HOY)
    sesion.commit()

    assert creadas_segunda_corrida == 0
    assert sesion.query(Alerta).count() == 1


def test_genera_alerta_de_vencido(sesion, datos):
    pedido_id = _crear_pedido(sesion, datos.cliente, datos.producto, HOY - timedelta(days=2))

    creadas = generar_alertas_pedidos(sesion, hoy=HOY)
    sesion.commit()

    assert creadas == 1
    alerta = sesion.query(Alerta).filter_by(pedido_id=pedido_id).one()
    assert alerta.tipo == "DESPACHO_VENCIDO"
    assert alerta.nivel == "ALTA"


def test_al_vencer_cierra_la_alerta_de_proximo_a_vencer(sesion, datos):
    pedido_id = _crear_pedido(sesion, datos.cliente, datos.producto, HOY)

    generar_alertas_pedidos(sesion, hoy=HOY)  # aún no vence: queda "próximo"
    generar_alertas_pedidos(sesion, hoy=HOY + timedelta(days=1))  # ya venció
    sesion.commit()

    alertas = sesion.query(Alerta).filter_by(pedido_id=pedido_id).order_by(Alerta.id).all()
    assert [a.tipo for a in alertas] == ["DESPACHO_PROXIMO", "DESPACHO_VENCIDO"]
    assert alertas[0].estado == "ATENDIDA"
    assert alertas[1].estado == "PENDIENTE"


def test_pedido_despachado_no_genera_mas_avisos(sesion, datos):
    fecha_limite = HOY - timedelta(days=2)
    pedido_id = _crear_pedido(sesion, datos.cliente, datos.producto, fecha_limite)
    pedido = sesion.get(Pedido, pedido_id)
    pedido.estado = "DESPACHADO"
    sesion.commit()

    creadas = generar_alertas_pedidos(sesion, hoy=HOY)
    sesion.commit()

    assert creadas == 0


def test_despachar_genera_alerta_realizado_y_cierra_las_anteriores(sesion, datos):
    pedido_id = _crear_pedido(sesion, datos.cliente, datos.producto, HOY - timedelta(days=1))
    generar_alertas_pedidos(sesion, hoy=HOY)
    sesion.commit()
    assert sesion.query(Alerta).filter_by(pedido_id=pedido_id, estado="PENDIENTE").count() == 1

    registrar_despacho(sesion, pedido_id=pedido_id, usuario_id=1, fecha_real=None)

    alertas = sesion.query(Alerta).filter_by(pedido_id=pedido_id).all()
    assert {a.tipo for a in alertas} == {"DESPACHO_VENCIDO", "DESPACHO_REALIZADO"}
    vencido = next(a for a in alertas if a.tipo == "DESPACHO_VENCIDO")
    realizado = next(a for a in alertas if a.tipo == "DESPACHO_REALIZADO")
    assert vencido.estado == "ATENDIDA"
    assert realizado.estado == "PENDIENTE"
    assert realizado.nivel == "MEDIA"  # fuera de plazo


def test_generar_alerta_despacho_realizado_directamente(sesion, datos):
    pedido_id = _crear_pedido(sesion, datos.cliente, datos.producto, HOY + timedelta(days=5))
    pedido = sesion.get(Pedido, pedido_id)

    alerta = generar_alerta_despacho_realizado(sesion, pedido, cumplio_plazo=True)
    sesion.commit()

    assert alerta.tipo == "DESPACHO_REALIZADO"
    assert alerta.nivel == "BAJA"
    assert "dentro del plazo" in alerta.mensaje
