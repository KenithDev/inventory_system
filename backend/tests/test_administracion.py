"""Correcciones de administrador: stock, cantidad de lote y anulación de venta.

Son operaciones fuera del flujo normal —el sistema se maneja con movimientos—,
así que lo que se prueba aquí es sobre todo lo que NO deben permitir: dejar el
stock en negativo, anular dos veces, o que las use alguien que no es el
administrador.

Nota sobre SQLite: no está el trigger `fn_actualizar_stock` (vive solo en
PostgreSQL), así que la anulación no mueve `stock_actual` en estas pruebas. Lo
que se verifica es el asiento de reverso que el trigger consumiría.
"""
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import get_db
from app.core.deps import usuario_actual
from app.core.errores import ConflictoEstado, ReferenciaInvalida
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
from app.services.administracion import corregir_cantidad_lote, corregir_stock
from app.services.ventas import (
    LineaVentaManual,
    anular_venta,
    registrar_venta_manual,
    siguiente_comprobante,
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
    Lote.__table__,
    TipoMovimiento.__table__,
    DocumentoVenta.__table__,
    MovimientoInventario.__table__,
    StockActual.__table__,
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
    rol = Rol(id=1, nombre="administrador", descripcion="Admin")
    sesion.add(rol)
    sesion.flush()
    sesion.add(Usuario(
        id=1, rol_id=rol.id, username="u_admin", email="admin@x.pe",
        password_hash="x", nombres="Administrador", activo=True,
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
        codigo_sku="F004", nombre="Filete de caballa", familia_id=fam.id,
        especie_id=esp.id, unidad_id=uni.id, stock_minimo=Decimal("0"),
        unidades_por_caja=48, precio_por_caja=Decimal("145"),
        precio_por_unidad=Decimal("3.02"), requiere_lote=True, activo=True,
    )
    sesion.add(producto)
    sesion.flush()

    lote = Lote(
        producto_id=producto.id, codigo_lote="L-2026-01-15-001",
        fecha_produccion=date(2026, 1, 15), fecha_vencimiento=date(2029, 1, 15),
        cantidad_inicial=Decimal("100"),
    )
    sesion.add(lote)
    sesion.flush()

    sesion.add(StockActual(
        producto_id=producto.id, ubicacion_id=ub.id, lote_id=lote.id,
        cantidad=Decimal("100"), unidades_sueltas=0,
    ))
    sesion.add_all([
        TipoMovimiento(codigo="SAL_VENTA", nombre="Venta", naturaleza="-"),
        TipoMovimiento(codigo="ENT_AJUSTE", nombre="Ajuste de entrada", naturaleza="+"),
        TipoMovimiento(codigo="SAL_APERTURA", nombre="Apertura", naturaleza="-"),
        TipoMovimiento(codigo="ENT_APERTURA", nombre="Unidades sueltas", naturaleza="+"),
    ])
    sesion.commit()

    return SimpleNamespace(
        producto=producto.id, ubicacion=ub.id, almacen=alm.id, lote=lote.id
    )


@pytest.fixture
def cliente(sesion):
    def _cliente(rol: str = "administrador"):
        app.dependency_overrides[get_db] = lambda: sesion
        app.dependency_overrides[usuario_actual] = lambda: SimpleNamespace(
            id=1, username=f"u_{rol}", email=f"{rol}@x.pe", nombres=f"Usuario {rol}",
            activo=True, rol=SimpleNamespace(nombre=rol),
        )
        return TestClient(app)

    yield _cliente
    app.dependency_overrides.clear()


def vender(sesion, datos, numero="000001", cantidad="10") -> dict:
    return registrar_venta_manual(
        sesion,
        tipo_documento="BOLETA", serie="B001", numero=numero,
        fecha_emision=date(2026, 8, 1),
        numero_doc_cliente="44556677", razon_social="Juan Pérez",
        ubicacion_id=datos.ubicacion,
        lineas=[LineaVentaManual(datos.producto, Decimal(cantidad), Decimal("145"))],
        usuario_id=1,
    )


# ═══════════════════════ Stock ═══════════════════════


def test_corregir_stock_fija_cajas_y_sueltas(sesion, datos):
    fila = corregir_stock(
        sesion, producto_id=datos.producto, ubicacion_id=datos.ubicacion,
        lote_id=datos.lote, cantidad=Decimal("87"), unidades_sueltas=12,
    )
    assert fila.cantidad == Decimal("87")
    assert fila.unidades_sueltas == 12


def test_corregir_stock_no_deja_negativos(sesion, datos):
    with pytest.raises(ReferenciaInvalida):
        corregir_stock(
            sesion, producto_id=datos.producto, ubicacion_id=datos.ubicacion,
            lote_id=datos.lote, cantidad=Decimal("-1"), unidades_sueltas=0,
        )


def test_corregir_stock_respeta_lo_reservado(sesion, datos):
    """Bajar el stock por debajo de lo comprometido dejaría pedidos sin cubrir."""
    fila = sesion.scalars(select(StockActual)).one()
    fila.cantidad_reservada = Decimal("20")
    sesion.commit()

    with pytest.raises(ConflictoEstado):
        corregir_stock(
            sesion, producto_id=datos.producto, ubicacion_id=datos.ubicacion,
            lote_id=datos.lote, cantidad=Decimal("5"), unidades_sueltas=0,
        )


def test_corregir_stock_exige_que_exista_la_fila(sesion, datos):
    with pytest.raises(ReferenciaInvalida):
        corregir_stock(
            sesion, producto_id=datos.producto, ubicacion_id=datos.ubicacion,
            lote_id=None, cantidad=Decimal("5"), unidades_sueltas=0,
        )


def test_solo_el_administrador_corrige_el_stock(cliente, datos):
    respuesta = cliente("almacen").put("/api/v1/stock", json={
        "producto_id": datos.producto, "ubicacion_id": datos.ubicacion,
        "lote_id": datos.lote, "cantidad": "50", "unidades_sueltas": 0,
    })
    assert respuesta.status_code == 403


def test_el_endpoint_de_stock_devuelve_el_contexto(cliente, datos):
    respuesta = cliente().put("/api/v1/stock", json={
        "producto_id": datos.producto, "ubicacion_id": datos.ubicacion,
        "lote_id": datos.lote, "cantidad": "50", "unidades_sueltas": 24,
    })
    assert respuesta.status_code == 200
    cuerpo = respuesta.json()
    assert cuerpo["codigo_sku"] == "F004"
    assert cuerpo["codigo_lote"] == "L-2026-01-15-001"
    assert cuerpo["unidades_sueltas"] == 24


# ═══════════════════════ Lote ═══════════════════════


def test_subir_la_produccion_sube_la_existencia(sesion, datos):
    lote = corregir_cantidad_lote(sesion, lote_id=datos.lote, cantidad_inicial=Decimal("120"))
    fila = sesion.scalars(select(StockActual)).one()
    assert lote.cantidad_inicial == Decimal("120")
    assert fila.cantidad == Decimal("120")  # 100 + 20 de diferencia


def test_bajar_la_produccion_baja_la_existencia(sesion, datos):
    corregir_cantidad_lote(sesion, lote_id=datos.lote, cantidad_inicial=Decimal("80"))
    fila = sesion.scalars(select(StockActual)).one()
    assert fila.cantidad == Decimal("80")


def test_no_se_puede_bajar_por_debajo_de_lo_vendido(sesion, datos):
    """Con 100 producidas y 90 en almacén, bajar a 5 dejaría −5 cajas."""
    fila = sesion.scalars(select(StockActual)).one()
    fila.cantidad = Decimal("10")
    sesion.commit()

    with pytest.raises(ConflictoEstado):
        corregir_cantidad_lote(sesion, lote_id=datos.lote, cantidad_inicial=Decimal("5"))


def test_corregir_a_la_misma_cantidad_no_cambia_nada(sesion, datos):
    corregir_cantidad_lote(sesion, lote_id=datos.lote, cantidad_inicial=Decimal("100"))
    fila = sesion.scalars(select(StockActual)).one()
    assert fila.cantidad == Decimal("100")


def test_solo_el_administrador_corrige_el_lote(cliente, datos):
    respuesta = cliente("almacen").patch(
        f"/api/v1/lotes/{datos.lote}", json={"cantidad_inicial": "120"}
    )
    assert respuesta.status_code == 403


# ═══════════════════════ Anulación ═══════════════════════


def test_anular_crea_el_asiento_de_reverso(sesion, datos):
    venta = vender(sesion, datos)
    resultado = anular_venta(
        sesion, documento_id=venta["documento_id"], motivo="Error de digitación",
        usuario_id=1,
    )
    assert resultado["movimientos_revertidos"] == 1

    reversos = sesion.scalars(
        select(MovimientoInventario)
        .join(TipoMovimiento, TipoMovimiento.id == MovimientoInventario.tipo_movimiento_id)
        .where(TipoMovimiento.codigo == "ENT_AJUSTE")
    ).all()
    assert len(reversos) == 1
    assert reversos[0].cantidad == Decimal("10")
    assert reversos[0].lote_id == datos.lote
    assert reversos[0].documento_ref == "ANUL-B001-000001"


def test_anular_marca_el_comprobante_y_su_motivo(sesion, datos):
    venta = vender(sesion, datos)
    anular_venta(sesion, documento_id=venta["documento_id"], motivo="Devolución", usuario_id=1)

    documento = sesion.get(DocumentoVenta, venta["documento_id"])
    assert documento.anulado_en is not None
    assert documento.motivo_anulacion == "Devolución"


def test_no_se_anula_dos_veces(sesion, datos):
    venta = vender(sesion, datos)
    anular_venta(sesion, documento_id=venta["documento_id"], motivo="Error", usuario_id=1)

    with pytest.raises(ConflictoEstado):
        anular_venta(sesion, documento_id=venta["documento_id"], motivo="Otra vez", usuario_id=1)


def test_anular_exige_motivo(sesion, datos):
    venta = vender(sesion, datos)
    with pytest.raises(ReferenciaInvalida):
        anular_venta(sesion, documento_id=venta["documento_id"], motivo="   ", usuario_id=1)


def test_anular_un_documento_inexistente_falla(sesion, datos):
    with pytest.raises(ReferenciaInvalida):
        anular_venta(sesion, documento_id=9999, motivo="Error", usuario_id=1)


def test_el_reverso_devuelve_en_la_misma_medida(sesion, datos):
    """Una venta por unidades se revierte en unidades, no en cajas."""
    fila = sesion.scalars(select(StockActual)).one()
    fila.unidades_sueltas = 30
    sesion.commit()

    venta = registrar_venta_manual(
        sesion,
        tipo_documento="BOLETA", serie="B001", numero="000002",
        fecha_emision=date(2026, 8, 1),
        numero_doc_cliente="44556677", razon_social="Juan Pérez",
        ubicacion_id=datos.ubicacion,
        lineas=[LineaVentaManual(
            datos.producto, Decimal("12"), Decimal("3.02"), es_unidad=True
        )],
        usuario_id=1,
    )
    anular_venta(sesion, documento_id=venta["documento_id"], motivo="Error", usuario_id=1)

    reverso = sesion.scalars(
        select(MovimientoInventario)
        .join(TipoMovimiento, TipoMovimiento.id == MovimientoInventario.tipo_movimiento_id)
        .where(TipoMovimiento.codigo == "ENT_AJUSTE")
    ).one()
    assert reverso.cantidad == Decimal("0")
    assert reverso.unidades == 12


def test_solo_el_administrador_anula(cliente, sesion, datos):
    venta = vender(sesion, datos)
    respuesta = cliente("almacen").post(
        f"/api/v1/documentos-venta/{venta['documento_id']}/anular",
        json={"motivo": "Error de digitación"},
    )
    assert respuesta.status_code == 403


def test_el_endpoint_de_anulacion_responde_el_resumen(cliente, sesion, datos):
    venta = vender(sesion, datos)
    respuesta = cliente().post(
        f"/api/v1/documentos-venta/{venta['documento_id']}/anular",
        json={"motivo": "Error de digitación"},
    )
    assert respuesta.status_code == 200
    cuerpo = respuesta.json()
    assert cuerpo["serie"] == "B001"
    assert cuerpo["movimientos_revertidos"] == 1
    assert cuerpo["motivo_anulacion"] == "Error de digitación"


def test_la_venta_anulada_no_suma_en_el_resumen(cliente, sesion, datos):
    venta = vender(sesion, datos)
    api = cliente()

    antes = api.get(
        "/api/v1/documentos-venta/reportes/resumen",
        params={"desde": "2026-08-01", "hasta": "2026-08-31"},
    ).json()
    assert Decimal(antes["total"]) == Decimal("1450.00")

    api.post(
        f"/api/v1/documentos-venta/{venta['documento_id']}/anular",
        json={"motivo": "Error"},
    )
    despues = api.get(
        "/api/v1/documentos-venta/reportes/resumen",
        params={"desde": "2026-08-01", "hasta": "2026-08-31"},
    ).json()
    assert Decimal(despues["total"]) == Decimal("0")
    assert despues["comprobantes"] == 0


# ═══════════════════════ Correlativo ═══════════════════════


def test_el_primer_correlativo_de_una_serie_es_uno(sesion):
    assert siguiente_comprobante(sesion, tipo_documento="BOLETA", serie="B001") == "000001"


def test_el_correlativo_sigue_al_ultimo_emitido(sesion, datos):
    vender(sesion, datos, numero="000007", cantidad="1")
    assert siguiente_comprobante(sesion, tipo_documento="BOLETA", serie="B001") == "000008"


def test_el_correlativo_ignora_numeros_no_numericos(sesion, datos):
    """El histórico se cargó con números como «202601»: no deben romper el conteo."""
    vender(sesion, datos, numero="ABC-1", cantidad="1")
    vender(sesion, datos, numero="000004", cantidad="1")
    assert siguiente_comprobante(sesion, tipo_documento="BOLETA", serie="B001") == "000005"


def test_el_correlativo_es_por_serie_y_tipo(sesion, datos):
    vender(sesion, datos, numero="000009", cantidad="1")
    assert siguiente_comprobante(sesion, tipo_documento="FACTURA", serie="F001") == "000001"


def test_el_endpoint_sugiere_la_serie_segun_el_tipo(cliente, datos):
    api = cliente()
    boleta = api.get(
        "/api/v1/documentos-venta/siguiente-numero", params={"tipo_documento": "BOLETA"}
    ).json()
    factura = api.get(
        "/api/v1/documentos-venta/siguiente-numero", params={"tipo_documento": "FACTURA"}
    ).json()
    assert boleta == {"serie": "B001", "numero": "000001"}
    assert factura == {"serie": "F001", "numero": "000001"}
