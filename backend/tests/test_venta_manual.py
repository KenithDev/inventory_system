"""Pruebas de la venta de mostrador — `registrar_venta_manual` y
`POST /documentos-venta/venta`.

Es el camino "uno por uno" equivalente a subir el Excel del facturador: crea
el comprobante Y descuenta el inventario en una sola operación, siempre del
lote que vence primero.

Nota sobre SQLite: estas pruebas no tienen el trigger `fn_actualizar_stock`
(existe solo en PostgreSQL, ver migración 0015), así que `stock_actual` no se
decrementa solo. Lo que se verifica aquí es la DECISIÓN — a qué lote se
imputa cada cantidad y qué queda registrado —, no el efecto del trigger, que
se cubre en test_kardex_postgres.py.
"""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import get_db
from app.core.deps import usuario_actual
from app.core.errores import CodigoDuplicado, ReferenciaInvalida, StockInsuficiente
from app.main import app
from app.models import (
    Almacen,
    Base,
    Cliente,
    DocumentoVenta,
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
from app.services.ventas import LineaVentaManual, registrar_venta_manual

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
    Lote.__table__,
    TipoMovimiento.__table__,
    MovimientoInventario.__table__,
    StockActual.__table__,
    DocumentoVenta.__table__,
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
    esp = Especie(codigo="C", nombre="Caballa")
    uni = UnidadMedida(nombre="Caja", abreviatura="CJA")
    alm = Almacen(codigo="ALM-CHANCAY", nombre="Almacén Chancay")
    sesion.add_all([fam, esp, uni, alm])
    sesion.flush()

    ub = Ubicacion(almacen_id=alm.id, codigo_qr="UB-CHA-A01", zona="A")
    sesion.add(ub)
    sesion.flush()

    producto = Producto(
        codigo_sku="P001", nombre="Filete de caballa", familia_id=fam.id,
        especie_id=esp.id, unidad_id=uni.id, stock_minimo=Decimal("0"),
        unidades_por_caja=48, requiere_lote=True, activo=True,
    )
    otro = Producto(
        codigo_sku="P028", nombre="Tall tomate machete", familia_id=fam.id,
        especie_id=esp.id, unidad_id=uni.id, stock_minimo=Decimal("0"),
        unidades_por_caja=24, requiere_lote=True, activo=True,
    )
    sesion.add_all([producto, otro])
    sesion.flush()

    # Dos lotes del mismo producto: el de enero vence antes, así que el FEFO
    # debe agotarlo primero aunque el otro tenga más existencia.
    lote_enero = Lote(
        producto_id=producto.id, codigo_lote="L-2026-01-P001",
        fecha_produccion=date(2026, 1, 15), fecha_vencimiento=date(2028, 1, 15),
        cantidad_inicial=Decimal("30"),
    )
    lote_junio = Lote(
        producto_id=producto.id, codigo_lote="L-2026-06-P001",
        fecha_produccion=date(2026, 6, 1), fecha_vencimiento=date(2028, 6, 1),
        cantidad_inicial=Decimal("100"),
    )
    lote_otro = Lote(
        producto_id=otro.id, codigo_lote="L-2026-01-P028",
        fecha_vencimiento=date(2028, 3, 1), cantidad_inicial=Decimal("50"),
    )
    sesion.add_all([lote_enero, lote_junio, lote_otro])
    sesion.flush()

    for lote, cantidad in (
        (lote_enero, "30"), (lote_junio, "100"), (lote_otro, "50"),
    ):
        sesion.add(StockActual(
            producto_id=lote.producto_id, ubicacion_id=ub.id,
            lote_id=lote.id, cantidad=Decimal(cantidad),
        ))

    sesion.add(TipoMovimiento(codigo="SAL_VENTA", nombre="Venta", naturaleza="-"))
    # Necesarios cuando la venta por unidad tiene que abrir una caja.
    sesion.add(TipoMovimiento(
        codigo="SAL_APERTURA", nombre="Caja abierta para vender suelto", naturaleza="-",
    ))
    sesion.add(TipoMovimiento(
        codigo="ENT_APERTURA", nombre="Unidades de una caja abierta", naturaleza="+",
    ))
    sesion.add(Cliente(ruc="20123456789", razon_social="Distribuidora ACME"))
    sesion.commit()

    return SimpleNamespace(
        producto=producto.id, otro=otro.id, ubicacion=ub.id, almacen=alm.id,
        lote_enero=lote_enero.id, lote_junio=lote_junio.id,
    )


@pytest.fixture
def cliente(sesion):
    # Registrar una venta ya no es de almacén: es solo administrador. El
    # valor por defecto pasa a "administrador" para que las pruebas de
    # lógica de negocio no dependan de un rol que perdió el acceso.
    def _cliente(rol: str = "administrador"):
        app.dependency_overrides[get_db] = lambda: sesion
        app.dependency_overrides[usuario_actual] = lambda: SimpleNamespace(
            id=1, username=f"u_{rol}", email=f"{rol}@x.pe", nombres=f"Usuario {rol}",
            activo=True, rol=SimpleNamespace(nombre=rol),
        )
        return TestClient(app)

    yield _cliente
    app.dependency_overrides.clear()


def venta_base(datos, **cambios) -> dict:
    cuerpo = {
        "tipo_documento": "BOLETA",
        "serie": "B001",
        "numero": "000123",
        "fecha_emision": "2026-08-01",
        "numero_doc_cliente": "44556677",
        "razon_social": "Juan Pérez",
        "ubicacion_id": datos.ubicacion,
        "lineas": [
            {"producto_id": datos.producto, "cantidad": "10", "valor_unitario": "118.00"}
        ],
    }
    cuerpo.update(cambios)
    return cuerpo


# ═══════════════════════ FEFO ═══════════════════════

def test_descuenta_del_lote_que_vence_primero(sesion, datos):
    resultado = registrar_venta_manual(
        sesion,
        tipo_documento="BOLETA", serie="B001", numero="1",
        fecha_emision=date(2026, 8, 1),
        numero_doc_cliente="44556677", razon_social="Juan Pérez",
        ubicacion_id=datos.ubicacion,
        lineas=[LineaVentaManual(datos.producto, Decimal("10"), Decimal("118"))],
        usuario_id=1,
    )
    lotes = resultado["lineas"][0].lotes
    assert [x.codigo_lote for x in lotes] == ["L-2026-01-P001"]
    assert lotes[0].cantidad == Decimal("10")


def test_reparte_entre_dos_lotes_cuando_el_primero_no_alcanza(sesion, datos):
    """40 cajas contra un lote de 30 y otro de 100: 30 del que vence antes y
    10 del siguiente, en ese orden."""
    resultado = registrar_venta_manual(
        sesion,
        tipo_documento="FACTURA", serie="F001", numero="1",
        fecha_emision=date(2026, 8, 1),
        numero_doc_cliente="20123456789", razon_social="Distribuidora ACME",
        ubicacion_id=datos.ubicacion,
        lineas=[LineaVentaManual(datos.producto, Decimal("40"), Decimal("118"))],
        usuario_id=1,
    )
    lotes = resultado["lineas"][0].lotes
    assert [x.codigo_lote for x in lotes] == ["L-2026-01-P001", "L-2026-06-P001"]
    assert [x.cantidad for x in lotes] == [Decimal("30"), Decimal("10")]


def test_un_movimiento_por_lote_todos_ligados_al_documento(sesion, datos):
    resultado = registrar_venta_manual(
        sesion,
        tipo_documento="FACTURA", serie="F001", numero="2",
        fecha_emision=date(2026, 8, 1),
        numero_doc_cliente="20123456789", razon_social="Distribuidora ACME",
        ubicacion_id=datos.ubicacion,
        lineas=[LineaVentaManual(datos.producto, Decimal("40"), Decimal("118"))],
        usuario_id=1,
    )
    movimientos = sesion.scalars(select(MovimientoInventario)).all()
    assert len(movimientos) == 2
    assert all(m.documento_venta_id == resultado["documento_id"] for m in movimientos)
    # `documento_ref` los reagrupa como una sola operación en el kardex.
    assert {m.documento_ref for m in movimientos} == {"F001-2"}


# ═══════════════════════ Cliente ═══════════════════════

def test_el_movimiento_guarda_el_precio(sesion, datos):
    """El importe de los reportes sale de cantidad × costo_unitario."""
    registrar_venta_manual(
        sesion,
        tipo_documento="BOLETA", serie="B001", numero="20",
        fecha_emision=date(2026, 8, 1),
        numero_doc_cliente="44556677", razon_social="Juan Pérez",
        ubicacion_id=datos.ubicacion,
        lineas=[LineaVentaManual(datos.producto, Decimal("10"), Decimal("118"))],
        usuario_id=1,
    )
    movimiento = sesion.scalars(select(MovimientoInventario)).first()
    assert movimiento.costo_unitario == Decimal("118")


def test_crea_el_cliente_si_no_existe(sesion, datos):
    resultado = registrar_venta_manual(
        sesion,
        tipo_documento="BOLETA", serie="B001", numero="3",
        fecha_emision=date(2026, 8, 1),
        numero_doc_cliente="44556677", razon_social="Juan Pérez",
        ubicacion_id=datos.ubicacion,
        lineas=[LineaVentaManual(datos.producto, Decimal("5"), Decimal("118"))],
        usuario_id=1,
    )
    assert resultado["cliente_nuevo"] is True
    assert sesion.scalar(select(Cliente).where(Cliente.ruc == "44556677")) is not None


def test_reutiliza_el_cliente_existente(sesion, datos):
    """Vender a mano y cargar el Excel no pueden duplicar al mismo cliente:
    ambos buscan por número de documento."""
    resultado = registrar_venta_manual(
        sesion,
        tipo_documento="FACTURA", serie="F001", numero="4",
        fecha_emision=date(2026, 8, 1),
        numero_doc_cliente="20123456789", razon_social="Otro nombre",
        ubicacion_id=datos.ubicacion,
        lineas=[LineaVentaManual(datos.producto, Decimal("5"), Decimal("118"))],
        usuario_id=1,
    )
    assert resultado["cliente_nuevo"] is False
    assert resultado["cliente"] == "Distribuidora ACME"
    assert len(sesion.scalars(select(Cliente)).all()) == 1


# ═══════════════════════ Montos ═══════════════════════

def test_separa_subtotal_e_igv_del_precio_con_igv(sesion, datos):
    """El usuario teclea el precio de la boleta (con IGV): 10 × 118 = 1180,
    que se descompone en 1000 de base y 180 de IGV."""
    resultado = registrar_venta_manual(
        sesion,
        tipo_documento="BOLETA", serie="B001", numero="5",
        fecha_emision=date(2026, 8, 1),
        numero_doc_cliente="44556677", razon_social="Juan Pérez",
        ubicacion_id=datos.ubicacion,
        lineas=[LineaVentaManual(datos.producto, Decimal("10"), Decimal("118"))],
        usuario_id=1,
    )
    assert resultado["total"] == Decimal("1180.00")
    assert resultado["subtotal"] == Decimal("1000.00")
    assert resultado["igv"] == Decimal("180.00")


def test_suma_varias_lineas_de_productos_distintos(sesion, datos):
    resultado = registrar_venta_manual(
        sesion,
        tipo_documento="FACTURA", serie="F001", numero="6",
        fecha_emision=date(2026, 8, 1),
        numero_doc_cliente="20123456789", razon_social="Distribuidora ACME",
        ubicacion_id=datos.ubicacion,
        lineas=[
            LineaVentaManual(datos.producto, Decimal("2"), Decimal("100")),
            LineaVentaManual(datos.otro, Decimal("3"), Decimal("50")),
        ],
        usuario_id=1,
    )
    assert resultado["total"] == Decimal("350.00")
    assert len(resultado["lineas"]) == 2


# ═══════════════════════ Rechazos ═══════════════════════

def test_rechaza_comprobante_repetido(sesion, datos):
    for _ in range(1):
        registrar_venta_manual(
            sesion,
            tipo_documento="BOLETA", serie="B001", numero="99",
            fecha_emision=date(2026, 8, 1),
            numero_doc_cliente="44556677", razon_social="Juan Pérez",
            ubicacion_id=datos.ubicacion,
            lineas=[LineaVentaManual(datos.producto, Decimal("1"), Decimal("118"))],
            usuario_id=1,
        )
    with pytest.raises(CodigoDuplicado):
        registrar_venta_manual(
            sesion,
            tipo_documento="BOLETA", serie="B001", numero="99",
            fecha_emision=date(2026, 8, 2),
            numero_doc_cliente="44556677", razon_social="Juan Pérez",
            ubicacion_id=datos.ubicacion,
            lineas=[LineaVentaManual(datos.producto, Decimal("1"), Decimal("118"))],
            usuario_id=1,
        )


def test_sin_stock_no_deja_documento_ni_movimientos(sesion, datos):
    """Todo o nada: 500 cajas contra 130 disponibles debe abortar sin dejar
    el comprobante creado a medias."""
    with pytest.raises(StockInsuficiente):
        registrar_venta_manual(
            sesion,
            tipo_documento="BOLETA", serie="B001", numero="7",
            fecha_emision=date(2026, 8, 1),
            numero_doc_cliente="44556677", razon_social="Juan Pérez",
            ubicacion_id=datos.ubicacion,
            lineas=[LineaVentaManual(datos.producto, Decimal("500"), Decimal("118"))],
            usuario_id=1,
        )
    sesion.rollback()
    assert sesion.scalars(select(DocumentoVenta)).all() == []
    assert sesion.scalars(select(MovimientoInventario)).all() == []


def test_la_segunda_linea_sin_stock_deshace_la_primera(sesion, datos):
    """La línea 1 sí alcanza y la 2 no: no puede quedar descontada la 1."""
    with pytest.raises(StockInsuficiente):
        registrar_venta_manual(
            sesion,
            tipo_documento="BOLETA", serie="B001", numero="8",
            fecha_emision=date(2026, 8, 1),
            numero_doc_cliente="44556677", razon_social="Juan Pérez",
            ubicacion_id=datos.ubicacion,
            lineas=[
                LineaVentaManual(datos.producto, Decimal("5"), Decimal("118")),
                LineaVentaManual(datos.otro, Decimal("9999"), Decimal("50")),
            ],
            usuario_id=1,
        )
    sesion.rollback()
    assert sesion.scalars(select(MovimientoInventario)).all() == []


def test_rechaza_ubicacion_inexistente(sesion, datos):
    with pytest.raises(ReferenciaInvalida):
        registrar_venta_manual(
            sesion,
            tipo_documento="BOLETA", serie="B001", numero="9",
            fecha_emision=date(2026, 8, 1),
            numero_doc_cliente="44556677", razon_social="Juan Pérez",
            ubicacion_id=9999,
            lineas=[LineaVentaManual(datos.producto, Decimal("1"), Decimal("118"))],
            usuario_id=1,
        )


def test_rechaza_venta_sin_lineas(sesion, datos):
    with pytest.raises(ReferenciaInvalida):
        registrar_venta_manual(
            sesion,
            tipo_documento="BOLETA", serie="B001", numero="10",
            fecha_emision=date(2026, 8, 1),
            numero_doc_cliente="44556677", razon_social="Juan Pérez",
            ubicacion_id=datos.ubicacion, lineas=[], usuario_id=1,
        )


# ═══════════════════════ Endpoint ═══════════════════════

def test_endpoint_registra_la_venta(cliente, datos):
    r = cliente().post("/api/v1/documentos-venta/venta", json=venta_base(datos))
    assert r.status_code == 201, r.text
    cuerpo = r.json()
    assert cuerpo["total"] == "1180.00"
    assert cuerpo["lineas"][0]["lotes"][0]["codigo_lote"] == "L-2026-01-P001"


def test_endpoint_devuelve_el_desglose_por_lote(cliente, datos):
    """Lo que la pantalla necesita para mostrar de dónde salió cada caja."""
    r = cliente().post(
        "/api/v1/documentos-venta/venta",
        json=venta_base(datos, lineas=[
            {"producto_id": datos.producto, "cantidad": "40", "valor_unitario": "118.00"}
        ]),
    )
    assert r.status_code == 201, r.text
    lotes = r.json()["lineas"][0]["lotes"]
    assert [x["codigo_lote"] for x in lotes] == ["L-2026-01-P001", "L-2026-06-P001"]
    assert lotes[0]["fecha_vencimiento"] == "2028-01-15"


def test_endpoint_rechaza_stock_insuficiente(cliente, datos):
    r = cliente().post(
        "/api/v1/documentos-venta/venta",
        json=venta_base(datos, lineas=[
            {"producto_id": datos.producto, "cantidad": "9999", "valor_unitario": "118.00"}
        ]),
    )
    # 422 y no 409: así mapea StockInsuficiente en app/core/errores.py.
    assert r.status_code == 422
    assert "insuficiente" in r.json()["detail"].lower()


def test_endpoint_rechaza_tipo_de_documento_invalido(cliente, datos):
    r = cliente().post(
        "/api/v1/documentos-venta/venta", json=venta_base(datos, tipo_documento="TICKET")
    )
    assert r.status_code == 422


def test_gerencia_no_puede_registrar_ventas(cliente, datos):
    r = cliente("gerencia").post("/api/v1/documentos-venta/venta", json=venta_base(datos))
    assert r.status_code == 403


# ═══════════════════ Venta por unidad suelta ═══════════════════

def _abrir_caja_manualmente(sesion, datos, unidades: int) -> None:
    """Simula la apertura de una caja: en SQLite no corren los triggers, así
    que se ajusta `stock_actual` a mano."""
    fila = sesion.scalars(
        select(StockActual).where(StockActual.lote_id == datos.lote_enero)
    ).one()
    fila.cantidad -= 1
    fila.unidades_sueltas = unidades
    sesion.commit()


def test_vender_unidades_descuenta_las_sueltas_no_las_cajas(sesion, datos):
    _abrir_caja_manualmente(sesion, datos, 48)

    registrar_venta_manual(
        sesion,
        tipo_documento="BOLETA", serie="B009", numero="1",
        fecha_emision=date(2026, 8, 1),
        numero_doc_cliente="44556677", razon_social="Juan Pérez",
        ubicacion_id=datos.ubicacion,
        lineas=[LineaVentaManual(datos.producto, Decimal("6"), Decimal("5"), es_unidad=True)],
        usuario_id=1,
    )
    movimiento = sesion.scalars(select(MovimientoInventario)).one()
    assert movimiento.cantidad == Decimal("0")
    assert movimiento.unidades == 6


def test_la_linea_aplicada_declara_su_medida(sesion, datos):
    _abrir_caja_manualmente(sesion, datos, 48)

    resultado = registrar_venta_manual(
        sesion,
        tipo_documento="BOLETA", serie="B009", numero="2",
        fecha_emision=date(2026, 8, 1),
        numero_doc_cliente="44556677", razon_social="Juan Pérez",
        ubicacion_id=datos.ubicacion,
        lineas=[
            LineaVentaManual(datos.producto, Decimal("6"), Decimal("5"), es_unidad=True),
            LineaVentaManual(datos.producto, Decimal("2"), Decimal("118")),
        ],
        usuario_id=1,
    )
    assert [linea.medida for linea in resultado["lineas"]] == ["UNIDAD", "CAJA"]


def test_sin_cajas_abiertas_no_se_puede_vender_por_unidad(sesion, datos):
    """Hay 180 cajas cerradas, pero cero unidades sueltas: son existencias
    distintas y hay que abrir una caja antes."""
    with pytest.raises(StockInsuficiente, match="Abre una caja"):
        registrar_venta_manual(
            sesion,
            tipo_documento="BOLETA", serie="B009", numero="3",
            fecha_emision=date(2026, 8, 1),
            numero_doc_cliente="44556677", razon_social="Juan Pérez",
            ubicacion_id=datos.ubicacion,
            lineas=[LineaVentaManual(datos.producto, Decimal("1"), Decimal("5"), es_unidad=True)],
            usuario_id=1,
        )


# ═══════════ Abrir caja durante la venta (abrir_si_falta) ═══════════

def test_sin_permiso_explicito_no_abre_cajas(sesion, datos):
    """Aunque haya 180 cajas, sin la casilla marcada no se abre ninguna."""
    with pytest.raises(StockInsuficiente):
        registrar_venta_manual(
            sesion,
            tipo_documento="BOLETA", serie="B010", numero="1",
            fecha_emision=date(2026, 8, 1),
            numero_doc_cliente="44556677", razon_social="Juan Pérez",
            ubicacion_id=datos.ubicacion,
            lineas=[LineaVentaManual(datos.producto, Decimal("3"), Decimal("5"), es_unidad=True)],
            usuario_id=1,
        )
    assert sesion.scalars(select(MovimientoInventario)).all() == []


def test_abre_una_sola_caja_del_lote_que_vence_primero(sesion, datos):
    """3 unidades de un producto de 48 por caja: basta con abrir una, y del
    lote de enero, que vence antes."""
    resultado = registrar_venta_manual(
        sesion,
        tipo_documento="BOLETA", serie="B010", numero="2",
        fecha_emision=date(2026, 8, 1),
        numero_doc_cliente="44556677", razon_social="Juan Pérez",
        ubicacion_id=datos.ubicacion,
        lineas=[
            LineaVentaManual(
                datos.producto, Decimal("3"), Decimal("5"),
                es_unidad=True, abrir_si_falta=True,
            )
        ],
        usuario_id=1,
    )
    aperturas = resultado["lineas"][0].aperturas
    assert len(aperturas) == 1
    assert aperturas[0].codigo_lote == "L-2026-01-P001"
    assert aperturas[0].cajas == 1
    assert aperturas[0].unidades_obtenidas == 48


def test_la_apertura_deja_su_rastro_en_el_kardex(sesion, datos):
    """Tres asientos: sale la caja, entran 48 unidades, salen 3 vendidas."""
    registrar_venta_manual(
        sesion,
        tipo_documento="BOLETA", serie="B010", numero="3",
        fecha_emision=date(2026, 8, 1),
        numero_doc_cliente="44556677", razon_social="Juan Pérez",
        ubicacion_id=datos.ubicacion,
        lineas=[
            LineaVentaManual(
                datos.producto, Decimal("3"), Decimal("5"),
                es_unidad=True, abrir_si_falta=True,
            )
        ],
        usuario_id=1,
    )
    movimientos = sesion.scalars(
        select(MovimientoInventario).order_by(MovimientoInventario.id)
    ).all()
    assert [(m.cantidad, m.unidades) for m in movimientos] == [
        (Decimal("1"), 0),   # SAL_APERTURA: sale una caja
        (Decimal("0"), 48),  # ENT_APERTURA: entran sus unidades
        (Decimal("0"), 3),   # SAL_VENTA: se venden 3
    ]
    # Todos comparten el documento de la venta: es una sola operación.
    assert {m.documento_ref for m in movimientos} == {"B010-3"}


def test_abre_varias_cajas_cuando_una_no_alcanza(sesion, datos):
    """100 unidades con cajas de 48: hacen falta tres."""
    resultado = registrar_venta_manual(
        sesion,
        tipo_documento="BOLETA", serie="B010", numero="4",
        fecha_emision=date(2026, 8, 1),
        numero_doc_cliente="44556677", razon_social="Juan Pérez",
        ubicacion_id=datos.ubicacion,
        lineas=[
            LineaVentaManual(
                datos.producto, Decimal("100"), Decimal("5"),
                es_unidad=True, abrir_si_falta=True,
            )
        ],
        usuario_id=1,
    )
    assert sum(a.cajas for a in resultado["lineas"][0].aperturas) == 3


def test_aprovecha_las_unidades_que_ya_estaban_sueltas(sesion, datos):
    """Con 5 sueltas y una venta de 10, solo se abre una caja por las 5 que
    faltan; las que ya estaban no se desperdician."""
    fila = sesion.scalars(
        select(StockActual).where(StockActual.lote_id == datos.lote_enero)
    ).one()
    fila.unidades_sueltas = 5
    sesion.commit()

    resultado = registrar_venta_manual(
        sesion,
        tipo_documento="BOLETA", serie="B010", numero="5",
        fecha_emision=date(2026, 8, 1),
        numero_doc_cliente="44556677", razon_social="Juan Pérez",
        ubicacion_id=datos.ubicacion,
        lineas=[
            LineaVentaManual(
                datos.producto, Decimal("10"), Decimal("5"),
                es_unidad=True, abrir_si_falta=True,
            )
        ],
        usuario_id=1,
    )
    linea = resultado["lineas"][0]
    assert sum(a.cajas for a in linea.aperturas) == 1
    assert sum(int(lote.cantidad) for lote in linea.lotes) == 10


def test_la_venta_historica_fecha_el_kardex_en_el_pasado(sesion, datos):
    """Al cargar historial, los asientos van al mes que corresponde.

    Sin esto los reportes por periodo amontonarían años de ventas en el día
    de la carga. Incluye los dos asientos de la apertura de caja.
    """
    momento = datetime(2026, 3, 31, 12, 0)
    registrar_venta_manual(
        sesion,
        tipo_documento="BOLETA", serie="B011", numero="1",
        fecha_emision=date(2026, 3, 31),
        numero_doc_cliente="44556677", razon_social="Juan Pérez",
        ubicacion_id=datos.ubicacion,
        lineas=[
            LineaVentaManual(datos.producto, Decimal("2"), Decimal("118")),
            LineaVentaManual(
                datos.producto, Decimal("3"), Decimal("5"),
                es_unidad=True, abrir_si_falta=True,
            ),
        ],
        usuario_id=1,
        fecha_movimiento=momento,
    )
    movimientos = sesion.scalars(select(MovimientoInventario)).all()
    assert len(movimientos) == 4  # venta en cajas + SAL/ENT apertura + venta suelta
    assert all(m.fecha_movimiento == momento for m in movimientos)


def test_sin_fecha_la_venta_se_sella_con_la_hora_actual(sesion, datos):
    """El caso normal no cambia: una venta de mostrador es de hoy."""
    registrar_venta_manual(
        sesion,
        tipo_documento="BOLETA", serie="B011", numero="2",
        fecha_emision=date(2026, 8, 1),
        numero_doc_cliente="44556677", razon_social="Juan Pérez",
        ubicacion_id=datos.ubicacion,
        lineas=[LineaVentaManual(datos.producto, Decimal("1"), Decimal("118"))],
        usuario_id=1,
    )
    movimiento = sesion.scalars(select(MovimientoInventario)).one()
    # El sello va en UTC, así que se compara con UTC: hacerlo contra la hora
    # local rompería la prueba entre las 19:00 y medianoche en Perú.
    ahora = datetime.now(timezone.utc).replace(tzinfo=None)
    assert abs(ahora - movimiento.fecha_movimiento) < timedelta(minutes=5)
