"""Pruebas de app/services/kpi.py — RF12 (EI), RF13 (RM) y RF14 (NCD).

Valores conocidos, calculados a mano:

  EI:  dos líneas de detalle en un conteo cerrado, sistema=100/fisica=90
       (diff −10, S/ 10 c/u) y sistema=50/fisica=55 (diff +5, S/ 20 c/u).
       Σ|diff| = 200, Σsistema = 2000; con precio uniforme:
       Σ|diff| = 15, Σsistema = 150 → EI = 15/150 = 0.1 exacto.

  RM:  una entrada de 100 antes de la semana (stock_inicio=1000), salida de 40
       en la semana (stock_fin=600) y comprobante vigente con subtotal=400.
       inventario_promedio = (1000+600)/2 = 800 → RM = 400/800 = 0.5 exacto.
       dias_cobertura = 7/0.5 = 14 exacto.

  NCD: líneas de pedido despachadas en la semana según `Despacho.cumplio_plazo`.
"""
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.models import (
    Almacen,
    Base,
    Cliente,
    Conteo,
    ConteoDetalle,
    Despacho,
    DocumentoVenta,
    Especie,
    Familia,
    IndicadorSemanal,
    MovimientoInventario,
    Pedido,
    PedidoDetalle,
    Producto,
    Rol,
    TipoMovimiento,
    Ubicacion,
    UnidadMedida,
    Usuario,
)
from app.services.kpi import (
    calcular_ei_semana,
    calcular_ncd_semana,
    calcular_rm_semana,
    calcular_y_guardar_semana,
    determinar_fase,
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
    Cliente.__table__,
    Pedido.__table__,
    PedidoDetalle.__table__,
    Despacho.__table__,
    Conteo.__table__,
    ConteoDetalle.__table__,
    TipoMovimiento.__table__,
    # La rotación descarta las ventas anuladas, así que consulta esta tabla
    # aunque estas pruebas no emitan comprobantes.
    DocumentoVenta.__table__,
    MovimientoInventario.__table__,
    IndicadorSemanal.__table__,
]

# Semana ISO fija y conocida para todas las pruebas: 2026-W10 (lunes 2 marzo).
ANIO = 2026
SEMANA = 10
LUNES = date.fromisocalendar(ANIO, SEMANA, 1)


def momento(dias: int = 0, horas: int = 0) -> datetime:
    """Instante dentro (o fuera) de la semana de prueba, relativo al lunes."""
    return datetime.combine(LUNES, datetime.min.time(), tzinfo=timezone.utc) + timedelta(
        days=dias, hours=horas
    )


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
    cli = Cliente(ruc="20123456789", razon_social="Pesquera del Sur", activo=True)
    sesion.add_all([fam, esp, uni, alm, cli])
    sesion.flush()

    ub = Ubicacion(almacen_id=alm.id, codigo_qr="UB-A01", zona="A")
    sesion.add(ub)
    sesion.flush()

    tipo_entrada = TipoMovimiento(codigo="ENTRADA", nombre="Entrada", naturaleza="+")
    tipo_salida = TipoMovimiento(codigo="SAL_VENTA", nombre="Venta", naturaleza="-")
    tipo_ajuste = TipoMovimiento(codigo="SAL_AJUSTE", nombre="Ajuste", naturaleza="-")
    sesion.add_all([tipo_entrada, tipo_salida, tipo_ajuste])
    sesion.flush()

    producto = Producto(
        codigo_sku="FIL-C", nombre="Filete de caballa", familia_id=fam.id, especie_id=esp.id,
        unidad_id=uni.id, stock_minimo=Decimal("100"), stock_maximo=Decimal("1000"),
        lead_time_dias=14, nivel_servicio=Decimal("0.95"), activo=True,
        precio_por_caja=Decimal("10"), precio_por_unidad=Decimal("0.25"),
        unidades_por_caja=48,
    )
    producto_2 = Producto(
        codigo_sku="FIL-D", nombre="Filete de dorado", familia_id=fam.id, especie_id=esp.id,
        unidad_id=uni.id, stock_minimo=Decimal("10"), stock_maximo=Decimal("100"),
        lead_time_dias=7, nivel_servicio=Decimal("0.95"), activo=True,
        precio_por_caja=Decimal("20"), precio_por_unidad=Decimal("0.50"),
        unidades_por_caja=48,
    )
    sesion.add_all([producto, producto_2])
    sesion.flush()
    sesion.commit()

    return SimpleNamespace(
        ubicacion=ub.id, producto=producto.id, producto_2=producto_2.id, cliente=cli.id,
        almacen=alm.id, usuario=1, tipo_entrada=tipo_entrada.id, tipo_salida=tipo_salida.id,
        tipo_ajuste=tipo_ajuste.id,
    )


def _crear_conteo_cerrado(
    sesion, ubicacion_id: int, cerrado_en: datetime, lineas: list[tuple]
) -> Conteo:
    """lineas: lista de (producto_id, cantidad_sistema, cantidad_fisica)."""
    conteo = Conteo(
        ubicacion_id=ubicacion_id, estado="CERRADO", iniciado_por=1,
        cerrado_por=1, cerrado_en=cerrado_en,
    )
    sesion.add(conteo)
    sesion.flush()
    for producto_id, sistema, fisica in lineas:
        sesion.add(ConteoDetalle(
            conteo_id=conteo.id, producto_id=producto_id,
            cantidad_sistema=sistema, cantidad_fisica=fisica, diferencia=fisica - sistema,
            capturado_por=1,
        ))
    sesion.commit()
    return conteo


def _crear_despacho(
    sesion, producto_id: int, cliente_id: int, fecha_real: datetime, cumplio: bool
) -> Despacho:
    pedido = Pedido(
        cliente_id=cliente_id, fecha_limite=fecha_real.date(), estado="DESPACHADO",
        creado_por=1,
        detalles=[PedidoDetalle(producto_id=producto_id, cantidad=Decimal("10"))],
    )
    sesion.add(pedido)
    sesion.flush()
    despacho = Despacho(
        pedido_id=pedido.id, fecha_real=fecha_real, cumplio_plazo=cumplio, registrado_por=1,
    )
    sesion.add(despacho)
    sesion.commit()
    return despacho


def _crear_movimiento(
    sesion, datos, tipo_movimiento_id: int, cantidad: Decimal, fecha_movimiento: datetime,
    costo_unitario: Decimal | None = Decimal("10"),
    unidades: int = 0,
) -> MovimientoInventario:
    movimiento = MovimientoInventario(
        uuid_operacion=uuid.uuid4(),
        producto_id=datos.producto,
        ubicacion_id=datos.ubicacion,
        tipo_movimiento_id=tipo_movimiento_id,
        usuario_id=datos.usuario,
        cantidad=cantidad,
        unidades=unidades,
        costo_unitario=costo_unitario,
        fecha_movimiento=fecha_movimiento,
    )
    sesion.add(movimiento)
    sesion.commit()
    return movimiento


def _crear_comprobante(
    sesion,
    datos,
    numero: str,
    subtotal: Decimal,
    fecha_emision: date,
    anulado_en: datetime | None = None,
) -> DocumentoVenta:
    doc = DocumentoVenta(
        tipo_documento="BOLETA", serie="B001", numero=numero, fecha_emision=fecha_emision,
        cliente_id=datos.cliente, almacen_id=datos.almacen, subtotal=subtotal,
        igv=(subtotal * Decimal("0.18")).quantize(Decimal("0.01")),
        total=(subtotal * Decimal("1.18")).quantize(Decimal("0.01")),
        anulado_en=anulado_en,
        motivo_anulacion="Error" if anulado_en else None,
    )
    sesion.add(doc)
    sesion.commit()
    return doc


# ═══════════════════════ EI ═══════════════════════

def test_ei_valores_conocidos(sesion, datos):
    _crear_conteo_cerrado(
        sesion, datos.ubicacion, momento(horas=10),
        lineas=[
            (datos.producto, Decimal("100"), Decimal("90")),
            (datos.producto_2, Decimal("50"), Decimal("55")),
        ],
    )

    resultado = calcular_ei_semana(sesion, ANIO, SEMANA)

    assert resultado.n_conteos == 1
    assert resultado.ei == Decimal("0.1")


def test_ei_sin_conteo_cerrado_es_none(sesion, datos):
    conteo = Conteo(ubicacion_id=datos.ubicacion, estado="ABIERTO", iniciado_por=1)
    sesion.add(conteo)
    sesion.commit()

    resultado = calcular_ei_semana(sesion, ANIO, SEMANA)

    assert resultado.ei is None
    assert resultado.n_conteos == 0


def test_ei_combina_dos_conteos_de_la_misma_semana(sesion, datos):
    linea_1 = [(datos.producto, Decimal("100"), Decimal("90"))]
    linea_2 = [(datos.producto, Decimal("50"), Decimal("55"))]
    _crear_conteo_cerrado(sesion, datos.ubicacion, momento(horas=8), linea_1)
    _crear_conteo_cerrado(sesion, datos.ubicacion, momento(dias=2), linea_2)

    resultado = calcular_ei_semana(sesion, ANIO, SEMANA)

    assert resultado.n_conteos == 2
    assert resultado.ei == Decimal("0.1")


def test_ei_ignora_conteo_fuera_de_la_semana(sesion, datos):
    linea_dentro = [(datos.producto, Decimal("100"), Decimal("90"))]
    linea_fuera = [(datos.producto, Decimal("999"), Decimal("1"))]
    _crear_conteo_cerrado(sesion, datos.ubicacion, momento(horas=10), linea_dentro)
    _crear_conteo_cerrado(sesion, datos.ubicacion, momento(dias=-1), linea_fuera)

    resultado = calcular_ei_semana(sesion, ANIO, SEMANA)

    assert resultado.n_conteos == 1
    assert resultado.ei == Decimal("0.1")


def test_ei_conteo_cerrado_sin_lineas_es_none(sesion, datos):
    _crear_conteo_cerrado(sesion, datos.ubicacion, momento(horas=10), lineas=[])

    resultado = calcular_ei_semana(sesion, ANIO, SEMANA)

    assert resultado.n_conteos == 0
    assert resultado.ei is None


def test_ei_excluye_conteo_con_menos_productos_que_el_minimo(sesion, datos, monkeypatch):
    monkeypatch.setattr(settings, "ei_min_productos_conteo", 2)
    _crear_conteo_cerrado(
        sesion, datos.ubicacion, momento(horas=9),
        lineas=[(datos.producto, Decimal("100"), Decimal("50"))],
    )
    _crear_conteo_cerrado(
        sesion, datos.ubicacion, momento(horas=10),
        lineas=[
            (datos.producto, Decimal("100"), Decimal("90")),
            (datos.producto_2, Decimal("50"), Decimal("55")),
        ],
    )

    resultado = calcular_ei_semana(sesion, ANIO, SEMANA)

    assert resultado.n_conteos == 1
    assert resultado.ei == Decimal("0.1")


# ═══════════════════════ NCD ═══════════════════════

def test_ncd_valores_conocidos(sesion, datos):
    _crear_despacho(sesion, datos.producto, datos.cliente, momento(horas=9), True)
    _crear_despacho(sesion, datos.producto, datos.cliente, momento(horas=10), True)
    _crear_despacho(sesion, datos.producto, datos.cliente, momento(horas=11), True)
    _crear_despacho(sesion, datos.producto, datos.cliente, momento(horas=12), False)

    resultado = calcular_ncd_semana(sesion, ANIO, SEMANA)

    assert resultado.n_despachos == 4
    assert resultado.n_lineas == 4
    assert resultado.ncd == Decimal("0.75")


def test_ncd_sin_despachos_es_none(sesion, datos):
    resultado = calcular_ncd_semana(sesion, ANIO, SEMANA)

    assert resultado.ncd is None
    assert resultado.n_despachos == 0
    assert resultado.n_lineas == 0


def test_ncd_ignora_despacho_de_la_semana_siguiente(sesion, datos):
    _crear_despacho(sesion, datos.producto, datos.cliente, momento(horas=9), True)
    _crear_despacho(sesion, datos.producto, datos.cliente, momento(dias=7, horas=1), False)

    resultado = calcular_ncd_semana(sesion, ANIO, SEMANA)

    assert resultado.n_despachos == 1
    assert resultado.n_lineas == 1
    assert resultado.ncd == Decimal("1")


def test_ncd_cuenta_por_lineas_de_pedido(sesion, datos):
    pedido_a_tiempo = Pedido(
        cliente_id=datos.cliente, fecha_limite=LUNES, estado="DESPACHADO", creado_por=1,
        detalles=[
            PedidoDetalle(producto_id=datos.producto, cantidad=Decimal("5")),
            PedidoDetalle(producto_id=datos.producto_2, cantidad=Decimal("3")),
        ],
    )
    pedido_tardio = Pedido(
        cliente_id=datos.cliente, fecha_limite=LUNES, estado="DESPACHADO", creado_por=1,
        detalles=[PedidoDetalle(producto_id=datos.producto, cantidad=Decimal("2"))],
    )
    sesion.add_all([pedido_a_tiempo, pedido_tardio])
    sesion.flush()
    sesion.add_all([
        Despacho(
            pedido_id=pedido_a_tiempo.id, fecha_real=momento(horas=9),
            cumplio_plazo=True, registrado_por=1,
        ),
        Despacho(
            pedido_id=pedido_tardio.id, fecha_real=momento(horas=10),
            cumplio_plazo=False, registrado_por=1,
        ),
    ])
    sesion.commit()

    resultado = calcular_ncd_semana(sesion, ANIO, SEMANA)

    assert resultado.n_despachos == 2
    assert resultado.n_lineas == 3
    assert resultado.ncd == Decimal("2") / Decimal("3")


# ═══════════════════════ RM ═══════════════════════

def test_rm_valores_conocidos(sesion, datos):
    """Todo en SOLES, con el producto a 10 la caja.

    Entran 100 cajas (S/ 1 000) y salen 40 (S/ 400); el inventario promedio
    es S/ 800. Un comprobante vigente con subtotal S/ 400 da RM = 400/800.
    """
    _crear_movimiento(sesion, datos, datos.tipo_entrada, Decimal("100"), momento(dias=-1))
    _crear_movimiento(sesion, datos, datos.tipo_salida, Decimal("40"), momento(horas=10))
    _crear_comprobante(sesion, datos, "1", Decimal("400"), LUNES)

    resultado = calcular_rm_semana(sesion, ANIO, SEMANA)

    assert resultado.ventas_del_periodo == Decimal("400")
    assert resultado.inventario_promedio == Decimal("800")
    assert resultado.rm == Decimal("0.5")
    assert resultado.dias_cobertura == Decimal("14")


def test_rm_sin_inventario_es_none(sesion, datos):
    resultado = calcular_rm_semana(sesion, ANIO, SEMANA)

    assert resultado.rm is None
    assert resultado.dias_cobertura is None
    assert resultado.inventario_promedio == Decimal("0")


def test_rm_sin_salidas_es_cero_no_none(sesion, datos):
    _crear_movimiento(sesion, datos, datos.tipo_entrada, Decimal("100"), momento(dias=-1))

    resultado = calcular_rm_semana(sesion, ANIO, SEMANA)

    assert resultado.inventario_promedio == Decimal("1000")
    assert resultado.ventas_del_periodo == Decimal("0")
    assert resultado.rm == Decimal("0")
    assert resultado.dias_cobertura is None


def test_rm_ignora_comprobante_anulado_y_semana_siguiente(sesion, datos):
    _crear_movimiento(sesion, datos, datos.tipo_entrada, Decimal("100"), momento(dias=-1))
    _crear_movimiento(sesion, datos, datos.tipo_salida, Decimal("40"), momento(horas=10))
    _crear_comprobante(sesion, datos, "1", Decimal("400"), LUNES)
    _crear_comprobante(
        sesion, datos, "2", Decimal("999"), LUNES, anulado_en=momento(horas=12),
    )
    _crear_comprobante(sesion, datos, "3", Decimal("888"), LUNES + timedelta(days=7))

    resultado = calcular_rm_semana(sesion, ANIO, SEMANA)

    assert resultado.ventas_del_periodo == Decimal("400")
    assert resultado.rm == Decimal("0.5")


# ═══════════════════════ fase y persistencia ═══════════════════════

def test_determinar_fase_sin_corte_configurado_es_posprueba(monkeypatch):
    monkeypatch.setattr(settings, "fase_corte_posprueba", None)
    assert determinar_fase(LUNES) == "POSPRUEBA"


def test_determinar_fase_con_corte_configurado(monkeypatch):
    monkeypatch.setattr(settings, "fase_corte_posprueba", LUNES)
    assert determinar_fase(LUNES - timedelta(days=7)) == "PREPRUEBA"
    assert determinar_fase(LUNES) == "POSPRUEBA"


def test_calcular_y_guardar_semana_hace_upsert(sesion, datos):
    linea_1 = [(datos.producto, Decimal("100"), Decimal("90"))]  # diff=100, sist=1000 -> EI=0.1
    _crear_conteo_cerrado(sesion, datos.ubicacion, momento(horas=10), linea_1)

    primera = calcular_y_guardar_semana(sesion, ANIO, SEMANA)
    sesion.commit()
    assert primera.ei == Decimal("0.1")

    # El segundo producto vale el doble (S/ 20 la caja), así que su
    # diferencia pesa más: Σvalor|dif| = 10×10 + 50×20 = 1 100 y
    # Σvalor sistema = 100×10 + 100×20 = 3 000 -> EI = 1100/3000.
    linea_2 = [(datos.producto_2, Decimal("100"), Decimal("50"))]
    _crear_conteo_cerrado(sesion, datos.ubicacion, momento(horas=11), linea_2)
    segunda = calcular_y_guardar_semana(sesion, ANIO, SEMANA)
    sesion.commit()

    filas = sesion.scalars(select(IndicadorSemanal)).all()
    assert len(filas) == 1
    assert segunda.id == primera.id
    assert segunda.ei == Decimal("0.36666667")


def test_calcular_y_guardar_semana_incluye_rm(sesion, datos):
    _crear_movimiento(sesion, datos, datos.tipo_entrada, Decimal("100"), momento(dias=-1))
    _crear_movimiento(sesion, datos, datos.tipo_salida, Decimal("40"), momento(horas=10))
    _crear_comprobante(sesion, datos, "1", Decimal("400"), LUNES)

    fila = calcular_y_guardar_semana(sesion, ANIO, SEMANA)
    sesion.commit()

    assert fila.rm == Decimal("0.5")
    assert fila.dias_cobertura == Decimal("14")


def test_el_ei_pondera_por_valor_no_por_cantidad(sesion, datos):
    """Dos diferencias iguales en cajas pesan distinto si los productos
    valen distinto: es lo que significa medir el EI en soles."""
    _crear_conteo_cerrado(
        sesion, datos.ubicacion, momento(horas=10),
        lineas=[
            (datos.producto, Decimal("100"), Decimal("90")),    # S/ 10: dif S/ 100
            (datos.producto_2, Decimal("100"), Decimal("90")),  # S/ 20: dif S/ 200
        ],
    )

    resultado = calcular_ei_semana(sesion, ANIO, SEMANA)

    # Σ|dif| = 300 sobre Σsistema = 3 000 -> EI = 0.1
    assert resultado.ei == Decimal("0.1")
