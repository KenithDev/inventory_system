"""Pruebas de app/api/v1/documentos_venta.py y app/services/ventas.py —
Bloque E del Plan de Fase 2.
"""
import uuid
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
    MovimientoInventario,
    Producto,
    Rol,
    TipoMovimiento,
    Ubicacion,
    UnidadMedida,
    Usuario,
)
from app.services.ventas import crear_documento_venta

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
    TipoMovimiento.__table__,
    MovimientoInventario.__table__,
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
    cliente = Cliente(ruc="20123456789", razon_social="Distribuidora ACME")
    sesion.add_all([fam, esp, uni, alm, cliente])
    sesion.flush()

    ub = Ubicacion(almacen_id=alm.id, codigo_qr="UB-A01", zona="A")
    sesion.add(ub)
    sesion.flush()

    producto = Producto(
        codigo_sku="FIL-C", nombre="Filete de caballa", familia_id=fam.id, especie_id=esp.id,
        unidad_id=uni.id, stock_minimo=Decimal("10"), unidades_por_caja=48,
        requiere_lote=False, activo=True,
    )
    sesion.add(producto)
    sesion.flush()

    salida = TipoMovimiento(codigo="SAL_VENTA", nombre="Salida por venta", naturaleza="-")
    entrada = TipoMovimiento(codigo="ENT_COMPRA", nombre="Entrada por compra", naturaleza="+")
    sesion.add_all([salida, entrada])
    sesion.flush()

    mov_venta = MovimientoInventario(
        uuid_operacion=uuid.uuid4(),
        producto_id=producto.id, ubicacion_id=ub.id, tipo_movimiento_id=salida.id,
        usuario_id=1, cantidad=Decimal("48"), costo_unitario=Decimal("10.50"),
        fecha_movimiento=date(2026, 8, 5),
    )
    mov_entrada = MovimientoInventario(
        uuid_operacion=uuid.uuid4(),
        producto_id=producto.id, ubicacion_id=ub.id, tipo_movimiento_id=entrada.id,
        usuario_id=1, cantidad=Decimal("100"), fecha_movimiento=date(2026, 8, 3),
    )
    sesion.add_all([mov_venta, mov_entrada])
    sesion.commit()

    return SimpleNamespace(
        producto=producto.id, ubicacion=ub.id, almacen=alm.id, cliente=cliente.id,
        mov_venta=mov_venta.id, mov_entrada=mov_entrada.id,
    )


@pytest.fixture
def cliente_http(sesion):
    app.dependency_overrides[get_db] = lambda: sesion

    # Documentos de venta ya no es de almacén: registrar es solo
    # administrador y consultar/reportes es admin/gerencia. El valor por
    # defecto pasa a "administrador".
    def como(rol: str = "administrador") -> TestClient:
        app.dependency_overrides[usuario_actual] = lambda: usuario(rol)
        return TestClient(app)

    yield como
    app.dependency_overrides.clear()


def _payload(datos, **overrides):
    base = {
        "tipo_documento": "BOLETA",
        "serie": "B001",
        "numero": "000123",
        "fecha_emision": "2026-08-05",
        "cliente_id": datos.cliente,
        "almacen_id": datos.almacen,
        "subtotal": "500.00",
        "igv": "90.00",
        "total": "590.00",
        "movimiento_ids": [datos.mov_venta],
    }
    base.update(overrides)
    return base


# ═══════════════════════ crear_documento_venta (servicio) ═══════════════════════

def test_crea_documento_y_enlaza_movimiento(sesion, datos):
    doc = crear_documento_venta(
        sesion, tipo_documento="BOLETA", serie="B001", numero="1",
        fecha_emision=date(2026, 8, 5), cliente_id=datos.cliente, almacen_id=datos.almacen,
        subtotal=Decimal("500"), igv=Decimal("90"), total=Decimal("590"),
        movimiento_ids=[datos.mov_venta],
    )
    movimiento = sesion.get(MovimientoInventario, datos.mov_venta)
    assert movimiento.documento_venta_id == doc.id


def test_rechaza_movimiento_de_entrada(sesion, datos):
    with pytest.raises(ReferenciaInvalida):
        crear_documento_venta(
            sesion, tipo_documento="BOLETA", serie="B001", numero="1",
            fecha_emision=date(2026, 8, 5), cliente_id=datos.cliente, almacen_id=datos.almacen,
            subtotal=Decimal("0"), igv=Decimal("0"), total=Decimal("0"),
            movimiento_ids=[datos.mov_entrada],
        )


def test_rechaza_movimiento_ya_facturado(sesion, datos):
    crear_documento_venta(
        sesion, tipo_documento="BOLETA", serie="B001", numero="1",
        fecha_emision=date(2026, 8, 5), cliente_id=datos.cliente, almacen_id=datos.almacen,
        subtotal=Decimal("500"), igv=Decimal("90"), total=Decimal("590"),
        movimiento_ids=[datos.mov_venta],
    )
    with pytest.raises(ConflictoEstado):
        crear_documento_venta(
            sesion, tipo_documento="BOLETA", serie="B001", numero="2",
            fecha_emision=date(2026, 8, 5), cliente_id=datos.cliente, almacen_id=datos.almacen,
            subtotal=Decimal("500"), igv=Decimal("90"), total=Decimal("590"),
            movimiento_ids=[datos.mov_venta],
        )


def test_rechaza_movimiento_inexistente(sesion, datos):
    with pytest.raises(ReferenciaInvalida):
        crear_documento_venta(
            sesion, tipo_documento="BOLETA", serie="B001", numero="1",
            fecha_emision=date(2026, 8, 5), cliente_id=datos.cliente, almacen_id=datos.almacen,
            subtotal=Decimal("0"), igv=Decimal("0"), total=Decimal("0"),
            movimiento_ids=[9999],
        )


# ═══════════════════════ API ═══════════════════════

def test_post_documentos_venta(cliente_http, datos):
    r = cliente_http().post("/api/v1/documentos-venta", json=_payload(datos))
    assert r.status_code == 201
    cuerpo = r.json()
    assert cuerpo["cliente"] == "Distribuidora ACME"
    assert cuerpo["total"] == "590.00"


def test_no_se_repite_el_comprobante(cliente_http, datos, sesion):
    cliente_http().post("/api/v1/documentos-venta", json=_payload(datos))
    mov2 = MovimientoInventario(
        uuid_operacion=uuid.uuid4(),
        producto_id=datos.producto, ubicacion_id=datos.ubicacion,
        tipo_movimiento_id=sesion.scalar(
            select(TipoMovimiento.id).where(TipoMovimiento.codigo == "SAL_VENTA")
        ),
        usuario_id=1, cantidad=Decimal("5"), fecha_movimiento=date(2026, 8, 6),
    )
    sesion.add(mov2)
    sesion.commit()

    r = cliente_http().post(
        "/api/v1/documentos-venta", json=_payload(datos, movimiento_ids=[mov2.id])
    )
    assert r.status_code == 409


def test_listar_documentos_venta(cliente_http, datos):
    cliente_http().post("/api/v1/documentos-venta", json=_payload(datos))
    r = cliente_http().get("/api/v1/documentos-venta")
    assert r.status_code == 200
    assert r.json()["total"] == 1


def test_reporte_por_producto(cliente_http, datos):
    cliente_http().post("/api/v1/documentos-venta", json=_payload(datos))

    r = cliente_http().get(
        "/api/v1/documentos-venta/reportes/por-producto",
        params={"producto_id": datos.producto, "anio": 2026, "mes": 8},
    )
    assert r.status_code == 200
    cuerpo = r.json()
    assert len(cuerpo["items"]) == 1
    linea = cuerpo["items"][0]
    assert linea["cantidad"] == "48.00"
    assert linea["valor_unitario"] == "10.5000"
    assert linea["total_linea"] == "504.00"
    assert cuerpo["total_mes"] == "504.00"


def test_reporte_por_producto_vacio_fuera_de_mes(cliente_http, datos):
    cliente_http().post("/api/v1/documentos-venta", json=_payload(datos))

    r = cliente_http().get(
        "/api/v1/documentos-venta/reportes/por-producto",
        params={"producto_id": datos.producto, "anio": 2026, "mes": 9},
    )
    assert r.json()["items"] == []


def test_reporte_mensual_separa_cajas_de_unidades(cliente_http, datos):
    cliente_http().post("/api/v1/documentos-venta", json=_payload(datos))

    r = cliente_http().get(
        "/api/v1/documentos-venta/reportes/mensual", params={"anio": 2026, "mes": 8}
    )
    assert r.status_code == 200
    linea = r.json()["items"][0]
    assert linea["almacen"] == "Principal"
    # `cantidad` del movimiento son CAJAS; la venta fue de 48 cajas cerradas.
    assert Decimal(linea["cajas"]) == Decimal("48")
    assert linea["unidades"] == 0


def test_una_venta_por_unidad_suelta_tambien_suma_importe(cliente_http, sesion, datos):
    """Regresión: el importe se calculaba como cajas × precio, así que toda
    venta de unidades sueltas (cajas = 0) aparecía como S/ 0."""
    salida = sesion.scalars(
        select(TipoMovimiento).where(TipoMovimiento.codigo == "SAL_VENTA")
    ).one()
    movimiento = MovimientoInventario(
        uuid_operacion=uuid.uuid4(),
        producto_id=datos.producto, ubicacion_id=datos.ubicacion,
        tipo_movimiento_id=salida.id, usuario_id=1,
        cantidad=Decimal("0"), unidades=3, costo_unitario=Decimal("1.46"),
        fecha_movimiento=date(2026, 8, 7),
    )
    sesion.add(movimiento)
    sesion.commit()

    cliente_http().post(
        "/api/v1/documentos-venta",
        json={**_payload(datos), "movimiento_ids": [movimiento.id],
              "serie": "B999", "numero": "1"},
    )

    reporte = cliente_http().get(
        "/api/v1/documentos-venta/reportes/mensual", params={"anio": 2026, "mes": 8}
    ).json()
    linea = next(i for i in reporte["items"] if i["serie"] == "B999")
    assert Decimal(linea["valor_venta"]) == Decimal("4.38")  # 3 × 1.46
    assert linea["unidades"] == 3
    assert Decimal(linea["cajas"]) == Decimal("0")


def test_resumen_por_rango_agrupa_mes_almacen_y_producto(cliente_http, datos):
    cliente_http().post("/api/v1/documentos-venta", json=_payload(datos))

    r = cliente_http().get(
        "/api/v1/documentos-venta/reportes/resumen",
        params={"desde": "2026-08-01", "hasta": "2026-08-31"},
    )
    assert r.status_code == 200
    cuerpo = r.json()
    assert cuerpo["comprobantes"] == 1
    assert Decimal(cuerpo["total"]) == Decimal("504.00")  # 48 cajas × 10.50
    assert [t["etiqueta"] for t in cuerpo["por_mes"]] == ["2026-08"]
    assert cuerpo["por_almacen"][0]["etiqueta"] == "Principal"
    assert cuerpo["por_producto"][0]["etiqueta"].startswith("FIL-C")


def test_resumen_ignora_lo_de_fuera_del_rango(cliente_http, datos):
    cliente_http().post("/api/v1/documentos-venta", json=_payload(datos))

    r = cliente_http().get(
        "/api/v1/documentos-venta/reportes/resumen",
        params={"desde": "2026-09-01", "hasta": "2026-09-30"},
    )
    assert r.json()["comprobantes"] == 0
    assert Decimal(r.json()["total"]) == Decimal("0")


def test_resumen_rechaza_un_rango_invertido(cliente_http, datos):
    r = cliente_http().get(
        "/api/v1/documentos-venta/reportes/resumen",
        params={"desde": "2026-09-01", "hasta": "2026-08-01"},
    )
    # 422 y no 400: así mapea ReferenciaInvalida en app/core/errores.py.
    assert r.status_code == 422
