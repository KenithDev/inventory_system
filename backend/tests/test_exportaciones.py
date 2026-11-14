"""Pruebas de exportaciones.py — datos de las fichas post-test (EI, RM, NCD).

Cada exportación trae, por semana, los dos insumos de la fórmula de su ficha
con el mismo criterio que el cálculo del sistema, más el detalle que los suma;
y respeta el rango de fechas y los roles.
"""
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.core.database import get_db
from app.core.deps import usuario_actual
from app.main import app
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
    DocumentoVenta.__table__,
    MovimientoInventario.__table__,
]

# 2026-W10: lunes 2 de marzo.
LUNES = date.fromisocalendar(2026, 10, 1)


def momento(dias: int = 0, horas: int = 12) -> datetime:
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


def usuario(rol: str):
    return SimpleNamespace(
        id=1, username=f"u_{rol}", email=f"{rol}@x.pe", nombres=f"Usuario {rol}",
        activo=True, rol=SimpleNamespace(nombre=rol),
    )


@pytest.fixture
def cliente(sesion):
    app.dependency_overrides[get_db] = lambda: sesion

    def como(rol: str = "administrador") -> TestClient:
        app.dependency_overrides[usuario_actual] = lambda: usuario(rol)
        return TestClient(app)

    yield como
    app.dependency_overrides.clear()


@pytest.fixture
def datos(sesion):
    rol = Rol(id=1, nombre="administrador", descripcion="Admin")
    sesion.add(rol)
    sesion.flush()
    sesion.add(Usuario(
        id=1, rol_id=rol.id, username="admin", email="admin@x.pe",
        password_hash="x", nombres="Ana Admin", activo=True,
    ))

    fam = Familia(codigo="FIL", nombre="FILETE")
    esp = Especie(codigo="CAB", nombre="Caballa")
    uni = UnidadMedida(nombre="Caja", abreviatura="CJA")
    alm = Almacen(codigo="ALM", nombre="Principal")
    cli = Cliente(ruc="20123456789", razon_social="Pesquera del Sur", activo=True)
    sesion.add_all([fam, esp, uni, alm, cli])
    sesion.flush()

    ub = Ubicacion(almacen_id=alm.id, codigo_qr="UB-A01", zona="A")
    entrada = TipoMovimiento(codigo="ENT_PRODUCCION", nombre="Producción", naturaleza="+")
    venta = TipoMovimiento(codigo="SAL_VENTA", nombre="Venta", naturaleza="-")
    sesion.add_all([ub, entrada, venta])
    sesion.flush()

    producto = Producto(
        codigo_sku="FIL-C", nombre="Filete de caballa", familia_id=fam.id, especie_id=esp.id,
        unidad_id=uni.id, stock_minimo=Decimal("10"), activo=True,
        precio_por_caja=Decimal("10"), precio_por_unidad=Decimal("0.25"),
        unidades_por_caja=48,
    )
    sesion.add(producto)
    sesion.commit()

    return SimpleNamespace(
        ubicacion=ub.id, producto=producto.id, cliente=cli.id, almacen=alm.id,
        entrada=entrada.id, venta=venta.id,
    )


def _movimiento(sesion, datos, tipo_id, cantidad, fecha, documento_id=None, unidades=0):
    sesion.add(MovimientoInventario(
        uuid_operacion=uuid.uuid4(), producto_id=datos.producto, ubicacion_id=datos.ubicacion,
        tipo_movimiento_id=tipo_id, usuario_id=1, cantidad=Decimal(cantidad),
        unidades=unidades, costo_unitario=Decimal("10"), fecha_movimiento=fecha,
        documento_venta_id=documento_id,
    ))
    sesion.commit()


def _comprobante(
    sesion,
    datos,
    numero: str,
    anulado: bool = False,
    subtotal: Decimal = Decimal("0"),
    fecha_emision: date = LUNES,
) -> int:
    doc = DocumentoVenta(
        tipo_documento="BOLETA", serie="B001", numero=numero, fecha_emision=fecha_emision,
        cliente_id=datos.cliente, almacen_id=datos.almacen, subtotal=subtotal,
        igv=(subtotal * Decimal("0.18")).quantize(Decimal("0.01")),
        total=(subtotal * Decimal("1.18")).quantize(Decimal("0.01")),
        anulado_en=momento(dias=1) if anulado else None,
        motivo_anulacion="Error" if anulado else None,
    )
    sesion.add(doc)
    sesion.commit()
    return doc.id


# ═══════════════════════ Conteos (EI) ═══════════════════════

def test_conteos_valoriza_diferencias_por_semana(cliente, sesion, datos):
    _movimiento(sesion, datos, datos.entrada, "100", momento(dias=-3))
    for estado in ("CERRADO", "ABIERTO"):
        conteo = Conteo(
            ubicacion_id=datos.ubicacion, estado=estado, iniciado_por=1,
            iniciado_en=momento(), cerrado_por=1 if estado == "CERRADO" else None,
            cerrado_en=momento(horas=15) if estado == "CERRADO" else None,
        )
        sesion.add(conteo)
        sesion.flush()
        sesion.add(ConteoDetalle(
            conteo_id=conteo.id, producto_id=datos.producto, cantidad_sistema=Decimal("100"),
            cantidad_fisica=Decimal("90"), diferencia=Decimal("-10"),
            unidades_sistema=5, unidades_fisicas=3, diferencia_unidades=-2, capturado_por=1,
        ))
    sesion.commit()

    r = cliente("almacen").get(
        "/api/v1/exportaciones/conteos",
        params={"desde": LUNES.isoformat(), "hasta": (LUNES + timedelta(days=6)).isoformat()},
    )

    assert r.status_code == 200
    cuerpo = r.json()
    # El conteo abierto todavía no cuenta para el EI.
    [fila] = cuerpo["detalle"]
    assert fila["semana"] == "02/03/2026 - 08/03/2026"
    assert fila["almacen"] == "Principal"
    assert fila["incluido_en_ei"] is True
    # Cada diferencia en su columna: |−10| cajas × S/ 10 y |−2| latas × S/ 0.25.
    assert Decimal(fila["valor_diferencia_cajas_soles"]) == Decimal("100")
    assert Decimal(fila["valor_diferencia_unidades_soles"]) == Decimal("0.5")
    assert Decimal(fila["valor_diferencia_soles"]) == Decimal("100.5")
    assert Decimal(fila["valor_sistema_soles"]) == Decimal("1001.25")

    [semana] = cuerpo["semanal"]
    assert semana["conteos_cerrados"] == 1
    assert Decimal(semana["valor_diferencia_cajas_soles"]) == Decimal("100")
    assert Decimal(semana["valor_diferencia_unidades_soles"]) == Decimal("0.5")
    assert Decimal(semana["valor_diferencia_soles"]) == Decimal("100.5")
    assert Decimal(semana["ei"]) == Decimal("100.5") / Decimal("1001.25")
    assert Decimal(semana["inventario_inicio_soles"]) == Decimal("1000")


def test_conteos_filtra_por_fecha_de_cierre(cliente, sesion, datos):
    for cierre in (momento(), momento(dias=30)):
        conteo = Conteo(
            ubicacion_id=datos.ubicacion, estado="CERRADO", iniciado_por=1,
            iniciado_en=cierre, cerrado_por=1, cerrado_en=cierre,
        )
        sesion.add(conteo)
        sesion.flush()
        sesion.add(ConteoDetalle(
            conteo_id=conteo.id, producto_id=datos.producto, cantidad_sistema=Decimal("1"),
            cantidad_fisica=Decimal("1"), diferencia=Decimal("0"), capturado_por=1,
        ))
    sesion.commit()

    r = cliente().get(
        "/api/v1/exportaciones/conteos",
        params={"desde": LUNES.isoformat(), "hasta": (LUNES + timedelta(days=6)).isoformat()},
    )

    assert r.status_code == 200
    assert len(r.json()["detalle"]) == 1
    assert len(r.json()["semanal"]) == 1


def test_conteos_sin_rango_cubre_las_semanas_con_datos(cliente, sesion, datos):
    for cierre in (momento(), momento(dias=14)):
        conteo = Conteo(
            ubicacion_id=datos.ubicacion, estado="CERRADO", iniciado_por=1,
            iniciado_en=cierre, cerrado_por=1, cerrado_en=cierre,
        )
        sesion.add(conteo)
        sesion.flush()
        sesion.add(ConteoDetalle(
            conteo_id=conteo.id, producto_id=datos.producto, cantidad_sistema=Decimal("1"),
            cantidad_fisica=Decimal("1"), diferencia=Decimal("0"), capturado_por=1,
        ))
    sesion.commit()

    semanal = cliente().get("/api/v1/exportaciones/conteos").json()["semanal"]

    # La semana del medio no tuvo conteos, pero aparece en cero.
    assert [s["conteos_cerrados"] for s in semanal] == [1, 0, 1]


def test_conteos_gerencia_no_tiene_acceso(cliente, datos):
    assert cliente("gerencia").get("/api/v1/exportaciones/conteos").status_code == 403


def test_conteos_excluye_de_totales_si_no_alcanza_minimo_productos(
    cliente, sesion, datos, monkeypatch
):
    monkeypatch.setattr(settings, "ei_min_productos_conteo", 2)
    original = sesion.get(Producto, datos.producto)
    otro = Producto(
        codigo_sku="FIL-J", nombre="Filete de jurel", familia_id=original.familia_id,
        especie_id=original.especie_id, unidad_id=original.unidad_id,
        stock_minimo=Decimal("10"), activo=True, precio_por_caja=Decimal("20"),
    )
    sesion.add(otro)
    sesion.flush()

    parcial = Conteo(
        ubicacion_id=datos.ubicacion, estado="CERRADO", iniciado_por=1,
        iniciado_en=momento(), cerrado_por=1, cerrado_en=momento(horas=10),
    )
    completo = Conteo(
        ubicacion_id=datos.ubicacion, estado="CERRADO", iniciado_por=1,
        iniciado_en=momento(), cerrado_por=1, cerrado_en=momento(horas=12),
    )
    sesion.add_all([parcial, completo])
    sesion.flush()
    sesion.add_all([
        ConteoDetalle(
            conteo_id=parcial.id, producto_id=datos.producto, cantidad_sistema=Decimal("100"),
            cantidad_fisica=Decimal("50"), diferencia=Decimal("-50"), capturado_por=1,
        ),
        ConteoDetalle(
            conteo_id=completo.id, producto_id=datos.producto, cantidad_sistema=Decimal("100"),
            cantidad_fisica=Decimal("90"), diferencia=Decimal("-10"), capturado_por=1,
        ),
        ConteoDetalle(
            conteo_id=completo.id, producto_id=otro.id, cantidad_sistema=Decimal("50"),
            cantidad_fisica=Decimal("55"), diferencia=Decimal("5"), capturado_por=1,
        ),
    ])
    sesion.commit()

    cuerpo = cliente("almacen").get(
        "/api/v1/exportaciones/conteos",
        params={"desde": LUNES.isoformat(), "hasta": (LUNES + timedelta(days=6)).isoformat()},
    ).json()

    por_conteo = {}
    for f in cuerpo["detalle"]:
        por_conteo[f["conteo_id"]] = f["incluido_en_ei"]
    assert por_conteo[parcial.id] is False
    assert por_conteo[completo.id] is True

    [semana] = cuerpo["semanal"]
    assert semana["conteos_cerrados"] == 1
    assert Decimal(semana["valor_diferencia_soles"]) == Decimal("200")
    assert Decimal(semana["valor_sistema_contado_soles"]) == Decimal("2000")
    assert Decimal(semana["ei"]) == Decimal("0.1")


# ═══════════════════════ Despachos (NCD) ═══════════════════════

def test_despachos_cuenta_a_tiempo_y_totales_por_semana(cliente, sesion, datos):
    original = sesion.get(Producto, datos.producto)
    otro = Producto(
        codigo_sku="FIL-J", nombre="Filete de jurel", familia_id=original.familia_id,
        especie_id=original.especie_id, unidad_id=original.unidad_id,
        stock_minimo=Decimal("10"), activo=True, precio_por_caja=Decimal("8"),
    )
    sesion.add(otro)
    sesion.flush()
    a_tiempo = Pedido(
        cliente_id=datos.cliente,
        detalles=[
            PedidoDetalle(producto_id=datos.producto, cantidad=Decimal("5")),
            PedidoDetalle(producto_id=otro.id, cantidad=Decimal("1.5")),
        ],
        fecha_limite=LUNES + timedelta(days=2), estado="DESPACHADO", creado_por=1,
    )
    tarde = Pedido(
        cliente_id=datos.cliente,
        detalles=[PedidoDetalle(producto_id=datos.producto, cantidad=Decimal("2"))],
        fecha_limite=LUNES - timedelta(days=1), estado="DESPACHADO", creado_por=1,
    )
    nunca_salio = Pedido(
        cliente_id=datos.cliente,
        detalles=[PedidoDetalle(producto_id=datos.producto, cantidad=Decimal("3"))],
        fecha_limite=LUNES + timedelta(days=3), estado="PENDIENTE", creado_por=1,
    )
    sesion.add_all([a_tiempo, tarde, nunca_salio])
    sesion.flush()
    sesion.add_all([
        Despacho(pedido_id=a_tiempo.id, fecha_real=momento(dias=1), cumplio_plazo=True,
                 registrado_por=1),
        Despacho(pedido_id=tarde.id, fecha_real=momento(dias=2), cumplio_plazo=False,
                 registrado_por=1),
    ])
    sesion.commit()

    r = cliente().get(
        "/api/v1/exportaciones/despachos",
        params={"desde": LUNES.isoformat(), "hasta": (LUNES + timedelta(days=6)).isoformat()},
    )

    assert r.status_code == 200
    cuerpo = r.json()
    # Cada línea de pedido despachada es una fila en el detalle.
    assert len(cuerpo["detalle"]) == 3
    assert {f["pedido_id"] for f in cuerpo["detalle"]} == {a_tiempo.id, tarde.id}
    [semana] = cuerpo["semanal"]
    assert semana["semana"] == "02/03/2026 - 08/03/2026"
    assert semana["lineas_a_tiempo"] == 2
    assert semana["lineas"] == 3


def test_despachos_rango_invertido_es_422(cliente, datos):
    r = cliente().get(
        "/api/v1/exportaciones/despachos",
        params={"desde": "2026-03-10", "hasta": "2026-03-01"},
    )
    assert r.status_code == 422


# ═══════════════════════ Ventas (RM) ═══════════════════════

def test_ventas_excluye_anuladas_y_reconstruye_inventario(cliente, sesion, datos):
    _movimiento(sesion, datos, datos.entrada, "100", momento(dias=-3))
    vigente = _comprobante(sesion, datos, "1", subtotal=Decimal("400"))
    anulado = _comprobante(sesion, datos, "2", anulado=True, subtotal=Decimal("50"))
    _movimiento(sesion, datos, datos.venta, "40", momento(dias=1), documento_id=vigente)
    _movimiento(sesion, datos, datos.venta, "5", momento(dias=2), documento_id=anulado)

    r = cliente("gerencia").get(
        "/api/v1/exportaciones/ventas",
        params={"desde": LUNES.isoformat(), "hasta": (LUNES + timedelta(days=6)).isoformat()},
    )

    assert r.status_code == 200
    cuerpo = r.json()
    [venta] = cuerpo["detalle"]
    assert venta["tipo_documento"] == "BOLETA"
    assert venta["serie"] == "B001"
    assert venta["numero"] == "1"
    assert Decimal(venta["subtotal"]) == Decimal("400")

    [semana] = cuerpo["semanal"]
    assert semana["semana"] == "02/03/2026 - 08/03/2026"
    assert semana["comprobantes"] == 1
    assert Decimal(semana["ventas_soles"]) == Decimal("400")
    # Valorizado a precio_por_caja (S/ 10): 100 cajas al abrir, 55 al cerrar.
    assert Decimal(semana["inventario_inicio_soles"]) == Decimal("1000")
    assert Decimal(semana["inventario_fin_soles"]) == Decimal("550")
    assert Decimal(semana["rm"]) == Decimal("400") / Decimal("775")
    # Y el desglose por producto que da esos totales: cajas × precio de caja.
    desglose = {f["momento"]: f for f in cuerpo["inventario"]}
    assert Decimal(desglose["inicio"]["cajas"]) == Decimal("100")
    assert Decimal(desglose["fin"]["cajas"]) == Decimal("55")
    assert Decimal(desglose["fin"]["precio_por_caja"]) == Decimal("10")


def test_ventas_sin_rango_exporta_todo_el_historial(cliente, sesion, datos):
    _movimiento(sesion, datos, datos.entrada, "100", momento(dias=-3))
    _comprobante(sesion, datos, "1", subtotal=Decimal("100"), fecha_emision=LUNES)
    _comprobante(
        sesion, datos, "2", subtotal=Decimal("100"), fecha_emision=LUNES + timedelta(days=15),
    )

    cuerpo = cliente().get("/api/v1/exportaciones/ventas").json()

    assert len(cuerpo["detalle"]) == 2
    # De la semana de la primera venta a la de la última, con la del medio en cero.
    assert [Decimal(s["ventas_soles"]) for s in cuerpo["semanal"]] == [
        Decimal("100"), Decimal("0"), Decimal("100"),
    ]
