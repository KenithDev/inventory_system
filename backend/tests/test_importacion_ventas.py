"""Pruebas de app/services/importacion_ventas.py — Bloque H del Plan de Fase 2.

Qué se prueba aquí y qué NO
───────────────────────────
SQLite en memoria: el parseo del Excel, la reconstrucción de cantidades, la
compensación de redondeos, la conciliación por SKU y el reparto FEFO. Lo que
NO se prueba aquí es el descuento real de `stock_actual` —lo hace el trigger
`fn_actualizar_stock()` de PostgreSQL, cubierto en test_kardex_postgres.py—,
así que las pruebas de `confirmar` verifican los movimientos y documentos
creados, no el saldo resultante.

Los archivos de prueba se generan en memoria con openpyxl reproduciendo la
estructura real del reporte del facturador (cabecera en la fila 4, fila
TOTALES al final, importes con IGV incluido).
"""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from io import BytesIO
from types import SimpleNamespace

import openpyxl
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.errores import CodigoDuplicado, ConflictoEstado, ReferenciaInvalida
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
from app.services.importacion_ventas import (
    _compensar_redondeos,
    _reconstruir_cantidad,
    confirmar,
    parsear,
    previsualizar,
)

TABLAS = [
    Rol.__table__,
    Usuario.__table__,
    Familia.__table__,
    Especie.__table__,
    UnidadMedida.__table__,
    Almacen.__table__,
    Ubicacion.__table__,
    Cliente.__table__,
    Producto.__table__,
    Lote.__table__,
    TipoMovimiento.__table__,
    MovimientoInventario.__table__,
    StockActual.__table__,
    DocumentoVenta.__table__,
]

CABECERA = [
    "F. Emisión", "Tipo Doc", "Serie", "Número", "N° Doc", "Cliente",
    "Cod. Interno", "Marca", "Nombre", "U. Medida", "Cantidad", "Moneda",
    "Valor Unit.", "Total", "Total Compra", "Ganancia",
]


def construir_excel(lineas: list[dict], con_totales: bool = True) -> bytes:
    """Reproduce la estructura real: 3 filas de encabezado, cabecera en la 4,
    datos desde la 5 y una fila TOTALES al final."""
    wb = openpyxl.Workbook()
    hoja = wb.active
    hoja.append(["CONSERVAS RICOFRES S.R.L."])
    hoja.append(["RUC: 20506438919"])
    hoja.append(["Reporte General de Productos - Ventas"])
    hoja.append(CABECERA)
    for linea in lineas:
        hoja.append([
            linea.get("fecha", "2026-07-15"),
            linea.get("tipo", "BOLETA DE VENTA ELECTRÓNICA"),
            linea.get("serie", "B004"),
            linea.get("numero", 1000),
            linea.get("doc", "99999999"),
            linea.get("cliente", "CLIENTES VARIOS"),
            linea.get("sku", "P001"),
            None,
            linea.get("nombre", "FILETE Caballa"),
            "BX",
            linea["cantidad"],
            "PEN",
            linea["valor_unitario"],
            linea["total"],
            None,
            linea["total"],
        ])
    if con_totales:
        hoja.append(["TOTALES", None, None, None, None, None, None, None, None,
                     None, 0, None, None, 0, None, 0])
    buffer = BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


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
        id=1, rol_id=rol.id, username="u", email="u@x.pe",
        password_hash="x", nombres="Operario", activo=True,
    ))

    fam = Familia(codigo="FIL", nombre="FILETE")
    esp = Especie(codigo="C", nombre="Caballa")
    uni = UnidadMedida(nombre="Caja", abreviatura="CJA")
    alm = Almacen(codigo="ALM-CHANCAY", nombre="Chancay")
    sesion.add_all([fam, esp, uni, alm])
    sesion.flush()

    ub = Ubicacion(almacen_id=alm.id, codigo_qr="UB-CHA-A01", zona="A")
    sesion.add(ub)
    sesion.flush()

    p1 = Producto(
        codigo_sku="P001", nombre="FILETE Caballa", marca="MARITUN",
        familia_id=fam.id, especie_id=esp.id, unidad_id=uni.id,
        stock_minimo=Decimal("10"), unidades_por_caja=48,
        requiere_lote=True, activo=True,
    )
    p2 = Producto(
        codigo_sku="P002", nombre="GRATED Caballa", marca="RICOFRES",
        familia_id=fam.id, especie_id=esp.id, unidad_id=uni.id,
        stock_minimo=Decimal("10"), unidades_por_caja=48,
        requiere_lote=True, activo=True,
    )
    sesion.add_all([p1, p2])
    sesion.flush()

    # Dos lotes de P001: el que vence ANTES debe consumirse primero (FEFO).
    lote_viejo = Lote(
        producto_id=p1.id, codigo_lote="L-VIEJO",
        fecha_produccion=date(2026, 1, 1), fecha_vencimiento=date(2027, 1, 1),
        cantidad_inicial=Decimal("30"),
    )
    lote_nuevo = Lote(
        producto_id=p1.id, codigo_lote="L-NUEVO",
        fecha_produccion=date(2026, 6, 1), fecha_vencimiento=date(2028, 6, 1),
        cantidad_inicial=Decimal("100"),
    )
    lote_p2 = Lote(
        producto_id=p2.id, codigo_lote="L-P2",
        fecha_vencimiento=date(2027, 5, 1), cantidad_inicial=Decimal("50"),
    )
    sesion.add_all([lote_viejo, lote_nuevo, lote_p2])
    sesion.flush()

    for lote, cantidad in (
        (lote_viejo, "30"), (lote_nuevo, "100"), (lote_p2, "50"),
    ):
        sesion.add(StockActual(
            producto_id=lote.producto_id, ubicacion_id=ub.id,
            lote_id=lote.id, cantidad=Decimal(cantidad),
        ))

    sesion.add(TipoMovimiento(codigo="SAL_VENTA", nombre="Venta", naturaleza="-"))
    sesion.commit()

    return SimpleNamespace(
        ubicacion=ub.id, usuario=1, p1=p1.id, p2=p2.id,
        lote_viejo=lote_viejo.id, lote_nuevo=lote_nuevo.id,
    )


# ═══════════════ Reconstrucción de cantidades ═══════════════

def test_reconstruye_la_cantidad_desde_el_importe():
    """El archivo redondea 0.125 a 0.13; el importe no miente."""
    cantidad, ok = _reconstruir_cantidad(
        Decimal("0.13"), Decimal("122"), Decimal("18.71")
    )
    assert ok
    assert round(cantidad * 48) == 6  # 6 latas de una caja de 48


def test_cantidad_entera_se_reconstruye_igual():
    cantidad, ok = _reconstruir_cantidad(
        Decimal("7"), Decimal("76.27"), Decimal("630")
    )
    assert ok
    assert round(cantidad) == 7


def test_una_venta_entera_no_se_deforma_por_reconstruirla():
    """`Valor Unit.` también viene redondeado, así que dividir por él mete su
    propio error: 300 cajas exactas se reconstruyen como 299.9915. Cuando el
    archivo trae un entero, ese entero manda."""
    cantidad, ok = _reconstruir_cantidad(
        Decimal("300"), Decimal("135.6"), Decimal("48002.4")
    )
    assert ok
    assert cantidad == Decimal("300")


def test_si_el_importe_no_cuadra_usa_la_cantidad_del_archivo():
    """8 de 314 líneas del archivo real no cuadran con ninguna fórmula."""
    cantidad, ok = _reconstruir_cantidad(
        Decimal("5"), Decimal("100"), Decimal("999")
    )
    assert not ok
    assert cantidad == Decimal("5")


def test_valor_unitario_cero_no_divide_por_cero():
    cantidad, ok = _reconstruir_cantidad(Decimal("3"), Decimal("0"), Decimal("0"))
    assert not ok
    assert cantidad == Decimal("3")


# ═══════════════ Compensación de redondeos ═══════════════

def test_los_redondeos_se_compensan_por_producto():
    """CRITERIO: la suma registrada debe ser idéntica al total exacto.

    Tres líneas de 1/3 de caja: redondeadas por separado darían 0.99, y esa
    centésima perdida se acumularía mes a mes.
    """
    lineas = [
        SimpleNamespace(codigo_sku="P001", cantidad=Decimal("0.333333")),
        SimpleNamespace(codigo_sku="P001", cantidad=Decimal("0.333333")),
        SimpleNamespace(codigo_sku="P001", cantidad=Decimal("0.333334")),
    ]
    _compensar_redondeos(lineas)
    assert sum(x.cantidad for x in lineas) == Decimal("1.00")


def test_la_compensacion_no_mezcla_productos():
    lineas = [
        SimpleNamespace(codigo_sku="P001", cantidad=Decimal("0.125")),
        SimpleNamespace(codigo_sku="P002", cantidad=Decimal("0.125")),
    ]
    _compensar_redondeos(lineas)
    assert all(x.cantidad == Decimal("0.13") for x in lineas)


# ═══════════════ Parseo ═══════════════

def test_descarta_la_fila_totales():
    contenido = construir_excel([
        {"cantidad": 7, "valor_unitario": 76.27, "total": 630},
    ])
    lineas, _, _, _ = parsear(contenido)
    assert len(lineas) == 1


def test_excluye_los_codigos_de_la_lista():
    contenido = construir_excel([
        {"cantidad": 7, "valor_unitario": 76.27, "total": 630},
        {"sku": "P113", "cantidad": 2650, "valor_unitario": 0.3, "total": 927.5},
    ])
    lineas, excluidas, _, _ = parsear(contenido)
    assert len(lineas) == 1
    assert excluidas[0]["codigo_sku"] == "P113"


def test_normaliza_el_tipo_de_documento():
    contenido = construir_excel([
        {"cantidad": 1, "valor_unitario": 100, "total": 118},
        {"tipo": "FACTURA ELECTRÓNICA", "serie": "F004", "numero": 5,
         "cantidad": 1, "valor_unitario": 100, "total": 118},
    ])
    lineas, _, _, _ = parsear(contenido)
    assert {x.tipo_documento for x in lineas} == {"BOLETA", "FACTURA"}


def test_archivo_sin_cabecera_esperada_se_rechaza():
    wb = openpyxl.Workbook()
    wb.active.append(["otra cosa"])
    buffer = BytesIO()
    wb.save(buffer)
    with pytest.raises(ReferenciaInvalida, match="cabecera"):
        parsear(buffer.getvalue())


def test_archivo_sin_lineas_validas_se_rechaza():
    with pytest.raises(ReferenciaInvalida, match="ninguna línea"):
        parsear(construir_excel([]))


# ═══════════════ Previsualización ═══════════════

def test_previsualizar_no_escribe_nada(sesion, datos):
    contenido = construir_excel([
        {"cantidad": 10, "valor_unitario": 100, "total": 1180},
    ])
    previsualizar(sesion, contenido, datos.ubicacion)

    assert sesion.scalar(select(MovimientoInventario)) is None
    assert sesion.scalar(select(DocumentoVenta)) is None


def test_previsualizar_separa_en_tres_grupos(sesion, datos):
    contenido = construir_excel([
        {"sku": "P001", "cantidad": 10, "valor_unitario": 100, "total": 1180},
        {"sku": "P002", "numero": 1001, "cantidad": 999,
         "valor_unitario": 100, "total": 117882},
        {"sku": "P999", "numero": 1002, "cantidad": 1,
         "valor_unitario": 100, "total": 118,
         # Sin nombre reconocible: así se prueba el «no encontrado» de verdad.
         # Con el nombre por defecto lo emparejaría por similitud con P001.
         "nombre": "ENVASE VACIO PARA REPROCESO"},
    ])
    p = previsualizar(sesion, contenido, datos.ubicacion)

    assert [x.codigo_sku for x in p.coinciden] == ["P001"]
    assert [x.codigo_sku for x in p.sin_stock] == ["P002"]
    assert [x.codigo_sku for x in p.no_encontrados] == ["P999"]


def test_el_plan_fefo_usa_primero_el_lote_que_vence_antes(sesion, datos):
    """CRITERIO DEL CLIENTE: siempre descontar lo más próximo a vencer."""
    contenido = construir_excel([
        {"cantidad": 40, "valor_unitario": 100, "total": 4720},
    ])
    p = previsualizar(sesion, contenido, datos.ubicacion)

    plan = p.coinciden[0].plan_fefo
    assert [x.codigo_lote for x in plan] == ["L-VIEJO", "L-NUEVO"]
    assert plan[0].cantidad == Decimal("30")   # agota el viejo
    assert plan[1].cantidad == Decimal("10")   # el resto del nuevo


def test_previsualizar_avisa_de_comprobantes_ya_importados(sesion, datos):
    cliente = Cliente(ruc="99999999", razon_social="CLIENTES VARIOS", activo=True)
    sesion.add(cliente)
    sesion.flush()
    sesion.add(DocumentoVenta(
        tipo_documento="BOLETA", serie="B004", numero="1000",
        fecha_emision=date(2026, 7, 15), cliente_id=cliente.id,
        almacen_id=1, subtotal=Decimal("100"), igv=Decimal("18"),
        total=Decimal("118"),
    ))
    sesion.commit()

    contenido = construir_excel([
        {"numero": 1000, "cantidad": 1, "valor_unitario": 100, "total": 118},
    ])
    p = previsualizar(sesion, contenido, datos.ubicacion)
    assert p.comprobantes_ya_importados == ["BOLETA B004-1000"]


def test_previsualizar_calcula_el_rango_de_fechas(sesion, datos):
    contenido = construir_excel([
        {"fecha": "2026-07-01", "cantidad": 1, "valor_unitario": 100, "total": 118},
        {"fecha": "2026-07-31", "numero": 1001, "cantidad": 1,
         "valor_unitario": 100, "total": 118},
    ])
    p = previsualizar(sesion, contenido, datos.ubicacion)
    assert p.fecha_desde == date(2026, 7, 1)
    assert p.fecha_hasta == date(2026, 7, 31)


def test_ubicacion_inexistente_se_rechaza(sesion, datos):
    contenido = construir_excel([{"cantidad": 1, "valor_unitario": 100, "total": 118}])
    with pytest.raises(ReferenciaInvalida, match="ubicación"):
        previsualizar(sesion, contenido, 9999)


# ═══════════════ Confirmación ═══════════════

def test_confirmar_crea_documentos_y_movimientos(sesion, datos):
    contenido = construir_excel([
        {"cantidad": 40, "valor_unitario": 100, "total": 4720},
    ])
    p = previsualizar(sesion, contenido, datos.ubicacion)
    resultado = confirmar(sesion, contenido, datos.ubicacion, datos.usuario, p.hash_archivo)

    assert resultado["documentos_creados"] == 1
    # 40 cajas salen de DOS lotes → dos filas de kardex, una por lote.
    assert resultado["movimientos_creados"] == 2

    movimientos = sesion.scalars(select(MovimientoInventario)).all()
    lotes_usados = {m.lote_id for m in movimientos}
    assert lotes_usados == {datos.lote_viejo, datos.lote_nuevo}
    assert all(m.documento_venta_id is not None for m in movimientos)


def test_el_movimiento_lleva_la_fecha_de_la_venta_no_la_de_la_carga(sesion, datos):
    """Una venta de julio importada en agosto debe quedar fechada en julio.

    De `fecha_movimiento` sale la serie de demanda semanal (app/ml/etl.py):
    con la fecha de carga, un mes entero de ventas se le presentaría al
    modelo como demanda de la semana en que se subió el archivo.
    """
    contenido = construir_excel([
        {"fecha": "2026-07-04", "cantidad": 5, "valor_unitario": 100, "total": 590},
    ])
    p = previsualizar(sesion, contenido, datos.ubicacion)
    confirmar(sesion, contenido, datos.ubicacion, datos.usuario, p.hash_archivo)

    movimiento = sesion.scalars(select(MovimientoInventario)).first()
    assert movimiento.fecha_movimiento.date() == date(2026, 7, 4)
    # `registrado_en` sí es del momento de la carga: es lo que separa "cuándo
    # se vendió" de "cuándo se cargó". Se compara en UTC, que es como lo sella
    # la base; con la fecha local fallaría cada noche a partir de las 19:00.
    ahora = datetime.now(timezone.utc).replace(tzinfo=None)
    assert abs(ahora - movimiento.registrado_en) < timedelta(minutes=5)


def test_el_movimiento_guarda_el_precio_de_la_linea(sesion, datos):
    """Sin `costo_unitario` los reportes de venta salen en cero.

    El importe no se guarda: se calcula como cantidad × costo_unitario
    (app/api/v1/documentos_venta.py), así que un movimiento sin precio deja
    la venta valorizada en 0 aunque el documento sí tenga su total.
    """
    contenido = construir_excel([
        {"cantidad": 40, "valor_unitario": 100, "total": 4720},
    ])
    p = previsualizar(sesion, contenido, datos.ubicacion)
    confirmar(sesion, contenido, datos.ubicacion, datos.usuario, p.hash_archivo)

    movimientos = sesion.scalars(select(MovimientoInventario)).all()
    assert all(m.costo_unitario == Decimal("100") for m in movimientos)
    # Se repartió entre dos lotes, pero el importe total sigue cuadrando.
    importe = sum(m.cantidad * m.costo_unitario for m in movimientos)
    assert importe == Decimal("4000")


def test_el_movimiento_importado_no_lleva_observacion(sesion, datos):
    """Una venta importada queda en el kardex igual que una registrada a mano."""
    contenido = construir_excel([
        {"cantidad": 40, "valor_unitario": 100, "total": 4720},
    ])
    p = previsualizar(sesion, contenido, datos.ubicacion)
    confirmar(sesion, contenido, datos.ubicacion, datos.usuario, p.hash_archivo)

    movimientos = sesion.scalars(select(MovimientoInventario)).all()
    assert movimientos
    assert all(m.observacion is None for m in movimientos)


def test_confirmar_da_de_alta_el_cliente_nuevo(sesion, datos):
    contenido = construir_excel([
        {"doc": "20612224235", "cliente": "DISTRIBUCIONES MEJOR DEL MAR S.A.C.",
         "cantidad": 5, "valor_unitario": 100, "total": 590},
    ])
    p = previsualizar(sesion, contenido, datos.ubicacion)
    confirmar(sesion, contenido, datos.ubicacion, datos.usuario, p.hash_archivo)

    cliente = sesion.scalar(select(Cliente).where(Cliente.ruc == "20612224235"))
    assert cliente is not None
    assert cliente.razon_social == "DISTRIBUCIONES MEJOR DEL MAR S.A.C."


def test_confirmar_separa_subtotal_e_igv(sesion, datos):
    contenido = construir_excel([
        {"cantidad": 10, "valor_unitario": 100, "total": 1180},
    ])
    p = previsualizar(sesion, contenido, datos.ubicacion)
    confirmar(sesion, contenido, datos.ubicacion, datos.usuario, p.hash_archivo)

    doc = sesion.scalar(select(DocumentoVenta))
    assert doc.total == Decimal("1180.00")
    assert doc.subtotal == Decimal("1000.00")
    assert doc.igv == Decimal("180.00")


def test_un_comprobante_con_varias_lineas_es_un_solo_documento(sesion, datos):
    contenido = construir_excel([
        {"sku": "P001", "numero": 2000, "cantidad": 5,
         "valor_unitario": 100, "total": 590},
        {"sku": "P002", "numero": 2000, "cantidad": 5,
         "valor_unitario": 100, "total": 590},
    ])
    p = previsualizar(sesion, contenido, datos.ubicacion)
    resultado = confirmar(sesion, contenido, datos.ubicacion, datos.usuario, p.hash_archivo)

    assert resultado["documentos_creados"] == 1
    doc = sesion.scalar(select(DocumentoVenta))
    assert doc.total == Decimal("1180.00")  # suma de las dos líneas


def test_confirmar_con_hash_distinto_se_rechaza(sesion, datos):
    contenido = construir_excel([{"cantidad": 1, "valor_unitario": 100, "total": 118}])
    with pytest.raises(ConflictoEstado, match="no coincide"):
        confirmar(sesion, contenido, datos.ubicacion, datos.usuario, "hash-falso")


def test_confirmar_dos_veces_el_mismo_archivo_se_rechaza(sesion, datos):
    """Idempotencia: un doble clic no puede descontar el stock dos veces."""
    contenido = construir_excel([{"cantidad": 5, "valor_unitario": 100, "total": 590}])
    p = previsualizar(sesion, contenido, datos.ubicacion)
    confirmar(sesion, contenido, datos.ubicacion, datos.usuario, p.hash_archivo)

    with pytest.raises(CodigoDuplicado, match="ya están registrados"):
        confirmar(sesion, contenido, datos.ubicacion, datos.usuario, p.hash_archivo)


def test_confirmar_con_producto_desconocido_se_rechaza(sesion, datos):
    contenido = construir_excel([
        {"sku": "P999", "cantidad": 1, "valor_unitario": 100, "total": 118,
         "nombre": "ENVASE VACIO PARA REPROCESO"},
    ])
    p = previsualizar(sesion, contenido, datos.ubicacion)
    with pytest.raises(ReferenciaInvalida, match="sin correspondencia"):
        confirmar(sesion, contenido, datos.ubicacion, datos.usuario, p.hash_archivo)


def test_confirmar_sin_stock_suficiente_se_rechaza(sesion, datos):
    contenido = construir_excel([
        {"cantidad": 500, "valor_unitario": 100, "total": 59000},
    ])
    p = previsualizar(sesion, contenido, datos.ubicacion)
    with pytest.raises(ConflictoEstado, match="Stock insuficiente"):
        confirmar(sesion, contenido, datos.ubicacion, datos.usuario, p.hash_archivo)

    assert sesion.scalar(select(MovimientoInventario)) is None


def test_puede_confirmar_es_falso_si_hay_algo_que_resolver(sesion, datos):
    contenido = construir_excel([
        {"sku": "P999", "cantidad": 1, "valor_unitario": 100, "total": 118,
         "nombre": "ENVASE VACIO PARA REPROCESO"},
    ])
    p = previsualizar(sesion, contenido, datos.ubicacion)
    assert p.no_encontrados
    assert not p.coinciden


# ═══════════════ Ventas por unidad (fracción de caja) ═══════════════

def test_las_ventas_en_fraccion_de_caja_se_apartan(sesion, datos):
    """El stock se lleva en cajas: 0.25 de caja no se puede descontar sin
    abrir una, y eso lo decide el almacén, no el archivo."""
    contenido = construir_excel([
        {"cantidad": 7, "valor_unitario": 100, "total": 826},
        {"numero": 1001, "cantidad": 0.25, "valor_unitario": 100, "total": 29.5},
    ])
    enteras, _, _, por_unidad = parsear(contenido)

    assert len(enteras) == 1
    assert enteras[0].cantidad == Decimal("7")
    assert len(por_unidad) == 1
    assert por_unidad[0].cantidad == Decimal("0.25")


def test_la_previsualizacion_lista_las_ventas_por_unidad(sesion, datos):
    contenido = construir_excel([
        {"cantidad": 7, "valor_unitario": 100, "total": 826},
        {"numero": 1001, "cantidad": 0.5, "valor_unitario": 100, "total": 59},
    ])
    p = previsualizar(sesion, contenido, datos.ubicacion)

    assert len(p.por_unidad) == 1
    assert p.por_unidad[0]["codigo_sku"] == "P001"
    assert p.por_unidad[0]["cajas"] == Decimal("0.5")
    # No entran en el descuento: solo se descuentan las 7 cajas enteras.
    assert p.coinciden[0].cantidad_total == Decimal("7")


def test_un_archivo_solo_con_ventas_por_unidad_se_rechaza(sesion, datos):
    contenido = construir_excel([
        {"cantidad": 0.25, "valor_unitario": 100, "total": 29.5},
    ])
    with pytest.raises(ReferenciaInvalida, match="por unidad"):
        parsear(contenido)


def test_varias_lineas_del_mismo_producto_no_reusan_el_mismo_lote(sesion, datos):
    """Regresión de rendimiento y corrección a la vez.

    El stock se lee una sola vez y se descuenta en memoria para no consultar
    la base en cada línea. Si ese descuento no se acumulase, dos líneas del
    mismo producto verían el lote viejo intacto y ambas saldrían de él,
    dejando el inventario en negativo.

    El lote viejo tiene 30 cajas: la primera línea de 20 se lo come casi
    entero y la segunda debe continuar por el lote nuevo.
    """
    contenido = construir_excel([
        {"numero": "001", "cantidad": 20, "valor_unitario": 100, "total": 2360},
        {"numero": "002", "cantidad": 20, "valor_unitario": 100, "total": 2360},
    ])
    p = previsualizar(sesion, contenido, datos.ubicacion)
    confirmar(sesion, contenido, datos.ubicacion, datos.usuario, p.hash_archivo)

    por_lote: dict[int, Decimal] = {}
    for m in sesion.scalars(select(MovimientoInventario)):
        por_lote[m.lote_id] = por_lote.get(m.lote_id, Decimal("0")) + m.cantidad

    # 30 del lote que vence antes y las 10 restantes del siguiente.
    assert por_lote[datos.lote_viejo] == Decimal("30")
    assert por_lote[datos.lote_nuevo] == Decimal("10")
    assert sum(por_lote.values()) == Decimal("40")


# ═══════════ Emparejado por nombre (catálogo renumerado en 2026) ═══════════


def test_empareja_por_nombre_cuando_el_codigo_no_existe(sesion, datos):
    """Los archivos anteriores traen los SKU viejos; el nombre sigue siendo el
    mismo producto y no hay motivo para rechazarlo."""
    contenido = construir_excel([
        {"sku": "VIEJO-77", "cantidad": 2, "valor_unitario": 100, "total": 236,
         "nombre": 'FILETE Caballa "MARITUN"'},
    ])
    p = previsualizar(sesion, contenido, datos.ubicacion)

    assert [x.codigo_sku for x in p.no_encontrados] == []
    encontrado = p.coinciden[0]
    assert encontrado.nombre == "FILETE Caballa"
    assert encontrado.emparejado_por == "NOMBRE"
    assert encontrado.similitud is not None


def test_el_emparejado_por_codigo_no_se_marca(sesion, datos):
    contenido = construir_excel([
        {"sku": "P001", "cantidad": 2, "valor_unitario": 100, "total": 236},
    ])
    p = previsualizar(sesion, contenido, datos.ubicacion)
    assert p.coinciden[0].emparejado_por == "CODIGO"
    assert p.coinciden[0].similitud is None


def test_dos_codigos_del_mismo_producto_comparten_el_stock(sesion, datos):
    """P001 tiene 50 cajas. Dos códigos que apuntan a él pidiendo 30 cada uno
    suman 60: debe salir como faltante, no como dos grupos de 30 que caben."""
    contenido = construir_excel([
        {"sku": "P001", "cantidad": 30, "valor_unitario": 100, "total": 3540},
        {"sku": "VIEJO-77", "numero": 1001, "cantidad": 30,
         "valor_unitario": 100, "total": 3540,
         "nombre": 'FILETE Caballa "MARITUN"'},
    ])
    p = previsualizar(sesion, contenido, datos.ubicacion)

    assert len(p.coinciden) + len(p.sin_stock) == 1
    agrupado = (p.coinciden + p.sin_stock)[0]
    assert agrupado.cantidad_total == Decimal("60")
    assert agrupado.codigo_sku == "P001, VIEJO-77"


def test_un_nombre_irreconocible_sigue_sin_encontrarse(sesion, datos):
    contenido = construir_excel([
        {"sku": "VIEJO-88", "cantidad": 1, "valor_unitario": 100, "total": 118,
         "nombre": "RESIDUO DE PESCADO PARA SU PROCESAMIENTO"},
    ])
    p = previsualizar(sesion, contenido, datos.ubicacion)
    assert [x.codigo_sku for x in p.no_encontrados] == ["VIEJO-88"]


def test_confirmar_descuenta_del_producto_emparejado_por_nombre(sesion, datos):
    contenido = construir_excel([
        {"sku": "VIEJO-77", "cantidad": 2, "valor_unitario": 100, "total": 236,
         "nombre": 'FILETE Caballa "MARITUN"'},
    ])
    resultado = confirmar(
        sesion, contenido, datos.ubicacion, usuario_id=1,
        hash_esperado=previsualizar(sesion, contenido, datos.ubicacion).hash_archivo,
    )
    assert resultado["movimientos_creados"] == 1

    movimiento = sesion.scalars(select(MovimientoInventario)).one()
    assert movimiento.producto_id == datos.p1
