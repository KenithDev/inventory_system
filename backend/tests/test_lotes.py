"""Pruebas de app/services/lotes.py y app/api/v1/lotes.py — Bloque D del Plan
de Fase 2 (lotes, FEFO, alertas de vencimiento).

Qué se prueba aquí y qué NO
───────────────────────────
SQLite en memoria: la lógica de negocio (generación de código, selección
FEFO, alertas de vencimiento) y el contrato de la API. Lo que NO se prueba
aquí es el trigger `fn_actualizar_stock()` reescrito por la migración 0015
(el guard `requiere_lote` a nivel de base, el UPSERT agrupado también por
lote_id) — eso exige PostgreSQL real y se cubre en test_kardex_postgres.py.
"""
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import get_db
from app.core.deps import usuario_actual
from app.core.errores import ReferenciaInvalida, StockInsuficiente
from app.main import app
from app.models import (
    Alerta,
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
from app.services.lotes import (
    LineaProduccion,
    _seleccionar_lotes_fefo,
    _siguiente_codigo_lote,
    abrir_caja,
    generar_alertas_vencimiento,
    registrar_produccion,
    registrar_produccion_multiple,
    registrar_salida_fefo,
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
    Lote.__table__,
    TipoMovimiento.__table__,
    MovimientoInventario.__table__,
    StockActual.__table__,
    Alerta.__table__,
]

HOY = date(2026, 8, 12)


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

    con_lote = Producto(
        codigo_sku="FIL-C", nombre="Filete de caballa", familia_id=fam.id, especie_id=esp.id,
        unidad_id=uni.id, stock_minimo=Decimal("10"), requiere_lote=True, activo=True,
        unidades_por_caja=48,
    )
    sin_lote = Producto(
        codigo_sku="FIL-D", nombre="Filete sin lote", familia_id=fam.id, especie_id=esp.id,
        unidad_id=uni.id, stock_minimo=Decimal("10"), requiere_lote=False, activo=True,
    )
    sesion.add_all([con_lote, sin_lote])
    sesion.flush()

    ent_produccion = TipoMovimiento(
        codigo="ENT_PRODUCCION", nombre="Entrada por producción", naturaleza="+"
    )
    sal_venta = TipoMovimiento(codigo="SAL_VENTA", nombre="Salida por venta", naturaleza="-")
    ent_compra = TipoMovimiento(codigo="ENT_COMPRA", nombre="Entrada por compra", naturaleza="+")
    sal_apertura = TipoMovimiento(
        codigo="SAL_APERTURA", nombre="Caja abierta", naturaleza="-"
    )
    ent_apertura = TipoMovimiento(
        codigo="ENT_APERTURA", nombre="Unidades de caja abierta", naturaleza="+"
    )
    sesion.add_all([ent_produccion, sal_venta, ent_compra, sal_apertura, ent_apertura])
    sesion.commit()

    return SimpleNamespace(
        producto=con_lote.id, producto_sin_lote=sin_lote.id, ubicacion=ub.id,
        ent_produccion=ent_produccion.id, sal_venta=sal_venta.id, ent_compra=ent_compra.id,
        usuario=1,
    )


@pytest.fixture
def cliente(sesion):
    app.dependency_overrides[get_db] = lambda: sesion

    # Lotes ya no es de almacén: registrar producción es de administrador y
    # consultar es admin/gerencia. El valor por defecto pasa a
    # "administrador" para que las pruebas de lógica de negocio no dependan
    # de un rol que perdió el acceso.
    def como(rol: str = "administrador") -> TestClient:
        app.dependency_overrides[usuario_actual] = lambda: usuario(rol)
        return TestClient(app)

    yield como
    app.dependency_overrides.clear()


def _stock(sesion, *, producto_id, ubicacion_id, lote_id, cantidad):
    sesion.add(StockActual(
        producto_id=producto_id, ubicacion_id=ubicacion_id, lote_id=lote_id, cantidad=cantidad,
    ))
    sesion.commit()


# ═══════════════════════ _siguiente_codigo_lote ═══════════════════════

def test_codigo_lote_correlativo_por_producto_y_dia(sesion, datos):
    c1 = _siguiente_codigo_lote(sesion, datos.producto, HOY)
    sesion.add(Lote(producto_id=datos.producto, codigo_lote=c1, cantidad_inicial=Decimal("0")))
    sesion.commit()

    c2 = _siguiente_codigo_lote(sesion, datos.producto, HOY)

    assert c1 == "L-2026-08-12-001"
    assert c2 == "L-2026-08-12-002"


def test_codigo_lote_no_choca_entre_productos_distintos(sesion, datos):
    c1 = _siguiente_codigo_lote(sesion, datos.producto, HOY)
    c2 = _siguiente_codigo_lote(sesion, datos.producto_sin_lote, HOY)
    assert c1 == c2 == "L-2026-08-12-001"


# ═══════════════════════ registrar_produccion ═══════════════════════

def test_registrar_produccion_crea_lote_y_movimiento(sesion, datos):
    lote = registrar_produccion(
        sesion, producto_id=datos.producto, ubicacion_id=datos.ubicacion,
        cantidad=Decimal("100"), fecha_produccion=HOY,
        fecha_vencimiento=HOY + timedelta(days=180), usuario_id=datos.usuario,
    )

    assert lote.codigo_lote == "L-2026-08-12-001"
    movimiento = sesion.scalar(select(MovimientoInventario))
    assert movimiento.lote_id == lote.id
    assert movimiento.tipo_movimiento_id == datos.ent_produccion
    assert movimiento.cantidad == Decimal("100")


# ═══════════════════════ _seleccionar_lotes_fefo ═══════════════════════

def test_fefo_elige_el_lote_que_vence_primero(sesion, datos):
    lote_lejano = Lote(
        producto_id=datos.producto, codigo_lote="L-A", cantidad_inicial=Decimal("50"),
        fecha_vencimiento=HOY + timedelta(days=90),
    )
    lote_cercano = Lote(
        producto_id=datos.producto, codigo_lote="L-B", cantidad_inicial=Decimal("50"),
        fecha_vencimiento=HOY + timedelta(days=10),
    )
    sesion.add_all([lote_lejano, lote_cercano])
    sesion.flush()
    _stock(sesion, producto_id=datos.producto, ubicacion_id=datos.ubicacion,
           lote_id=lote_lejano.id, cantidad=Decimal("50"))
    _stock(sesion, producto_id=datos.producto, ubicacion_id=datos.ubicacion,
           lote_id=lote_cercano.id, cantidad=Decimal("50"))

    asignaciones = _seleccionar_lotes_fefo(sesion, datos.producto, datos.ubicacion, Decimal("30"))

    assert len(asignaciones) == 1
    assert asignaciones[0].lote_id == lote_cercano.id
    assert asignaciones[0].cantidad == Decimal("30")


def test_fefo_reparte_entre_varios_lotes_si_uno_no_alcanza(sesion, datos):
    lote1 = Lote(
        producto_id=datos.producto, codigo_lote="L-A", cantidad_inicial=Decimal("20"),
        fecha_vencimiento=HOY + timedelta(days=5),
    )
    lote2 = Lote(
        producto_id=datos.producto, codigo_lote="L-B", cantidad_inicial=Decimal("50"),
        fecha_vencimiento=HOY + timedelta(days=20),
    )
    sesion.add_all([lote1, lote2])
    sesion.flush()
    _stock(sesion, producto_id=datos.producto, ubicacion_id=datos.ubicacion,
           lote_id=lote1.id, cantidad=Decimal("20"))
    _stock(sesion, producto_id=datos.producto, ubicacion_id=datos.ubicacion,
           lote_id=lote2.id, cantidad=Decimal("50"))

    asignaciones = _seleccionar_lotes_fefo(sesion, datos.producto, datos.ubicacion, Decimal("35"))

    assert [a.lote_id for a in asignaciones] == [lote1.id, lote2.id]
    assert [a.cantidad for a in asignaciones] == [Decimal("20"), Decimal("15")]


def test_fefo_lanza_stock_insuficiente_sin_tocar_la_base(sesion, datos):
    lote = Lote(
        producto_id=datos.producto, codigo_lote="L-A", cantidad_inicial=Decimal("10"),
        fecha_vencimiento=HOY,
    )
    sesion.add(lote)
    sesion.flush()
    _stock(sesion, producto_id=datos.producto, ubicacion_id=datos.ubicacion,
           lote_id=lote.id, cantidad=Decimal("10"))

    with pytest.raises(StockInsuficiente):
        _seleccionar_lotes_fefo(sesion, datos.producto, datos.ubicacion, Decimal("999"))

    assert sesion.scalar(select(MovimientoInventario)) is None


# ═══════════════════════ registrar_salida_fefo ═══════════════════════

def test_salida_fefo_genera_un_movimiento_por_lote_con_mismo_documento(sesion, datos):
    lote1 = Lote(
        producto_id=datos.producto, codigo_lote="L-A", cantidad_inicial=Decimal("20"),
        fecha_vencimiento=HOY + timedelta(days=5),
    )
    lote2 = Lote(
        producto_id=datos.producto, codigo_lote="L-B", cantidad_inicial=Decimal("50"),
        fecha_vencimiento=HOY + timedelta(days=20),
    )
    sesion.add_all([lote1, lote2])
    sesion.flush()
    _stock(sesion, producto_id=datos.producto, ubicacion_id=datos.ubicacion,
           lote_id=lote1.id, cantidad=Decimal("20"))
    _stock(sesion, producto_id=datos.producto, ubicacion_id=datos.ubicacion,
           lote_id=lote2.id, cantidad=Decimal("50"))

    movimientos = registrar_salida_fefo(
        sesion, producto_id=datos.producto, ubicacion_id=datos.ubicacion,
        tipo_movimiento_id=datos.sal_venta, cantidad_total=Decimal("35"),
        usuario_id=datos.usuario,
    )

    assert len(movimientos) == 2
    assert {m.documento_ref for m in movimientos} == {movimientos[0].documento_ref}
    assert movimientos[0].documento_ref.startswith("FEFO-")


def test_salida_fefo_rechaza_producto_sin_requiere_lote(sesion, datos):
    with pytest.raises(ReferenciaInvalida):
        registrar_salida_fefo(
            sesion, producto_id=datos.producto_sin_lote, ubicacion_id=datos.ubicacion,
            tipo_movimiento_id=datos.sal_venta, cantidad_total=Decimal("10"),
            usuario_id=datos.usuario,
        )


def test_salida_fefo_rechaza_tipo_de_entrada(sesion, datos):
    with pytest.raises(ReferenciaInvalida):
        registrar_salida_fefo(
            sesion, producto_id=datos.producto, ubicacion_id=datos.ubicacion,
            tipo_movimiento_id=datos.ent_compra, cantidad_total=Decimal("10"),
            usuario_id=datos.usuario,
        )


# ═══════════════════════ generar_alertas_vencimiento ═══════════════════════

def test_genera_alerta_para_lote_dentro_del_umbral(sesion, datos):
    lote = Lote(
        producto_id=datos.producto, codigo_lote="L-A", cantidad_inicial=Decimal("10"),
        fecha_vencimiento=HOY + timedelta(days=5),
    )
    sesion.add(lote)
    sesion.flush()
    _stock(sesion, producto_id=datos.producto, ubicacion_id=datos.ubicacion,
           lote_id=lote.id, cantidad=Decimal("10"))

    creadas = generar_alertas_vencimiento(sesion, hoy=HOY)

    # 5 días caen dentro de los tres umbrales (30, 15 y 7): una alerta por cada uno.
    assert creadas == 3
    tipos = sesion.scalars(select(Alerta.valor_referencia)).all()
    assert sorted(tipos) == [Decimal("7"), Decimal("15"), Decimal("30")]


def test_no_genera_alerta_si_no_hay_existencia(sesion, datos):
    lote = Lote(
        producto_id=datos.producto, codigo_lote="L-A", cantidad_inicial=Decimal("10"),
        fecha_vencimiento=HOY + timedelta(days=5),
    )
    sesion.add(lote)
    sesion.flush()
    _stock(sesion, producto_id=datos.producto, ubicacion_id=datos.ubicacion,
           lote_id=lote.id, cantidad=Decimal("0"))

    creadas = generar_alertas_vencimiento(sesion, hoy=HOY)
    assert creadas == 0


def test_no_duplica_alerta_ya_pendiente_del_mismo_umbral(sesion, datos):
    lote = Lote(
        producto_id=datos.producto, codigo_lote="L-A", cantidad_inicial=Decimal("10"),
        fecha_vencimiento=HOY + timedelta(days=5),
    )
    sesion.add(lote)
    sesion.flush()
    _stock(sesion, producto_id=datos.producto, ubicacion_id=datos.ubicacion,
           lote_id=lote.id, cantidad=Decimal("10"))

    generar_alertas_vencimiento(sesion, hoy=HOY)
    otra_vez = generar_alertas_vencimiento(sesion, hoy=HOY)

    assert otra_vez == 0


# ═══════════════════════ API ═══════════════════════

def test_post_lotes_registra_produccion(cliente, datos):
    r = cliente().post("/api/v1/lotes", json={
        "producto_id": datos.producto, "ubicacion_id": datos.ubicacion,
        "cantidad": "100", "fecha_produccion": str(HOY),
        "fecha_vencimiento": str(HOY + timedelta(days=180)),
    })
    assert r.status_code == 201
    cuerpo = r.json()
    assert cuerpo["codigo_lote"] == "L-2026-08-12-001"
    assert cuerpo["existencia"] == "100"


def test_get_lotes_por_vencer(cliente, datos, sesion):
    lote = Lote(
        producto_id=datos.producto, codigo_lote="L-A", cantidad_inicial=Decimal("10"),
        fecha_vencimiento=date.today() + timedelta(days=5),
    )
    sesion.add(lote)
    sesion.flush()
    _stock(sesion, producto_id=datos.producto, ubicacion_id=datos.ubicacion,
           lote_id=lote.id, cantidad=Decimal("10"))

    r = cliente().get("/api/v1/lotes/por-vencer", params={"dias": 30})
    assert r.status_code == 200
    assert len(r.json()) == 1
    assert r.json()[0]["codigo_lote"] == "L-A"


def test_movimientos_post_exige_lote_si_el_producto_lo_requiere(cliente, datos):
    r = cliente().post("/api/v1/movimientos", json={
        "producto_id": datos.producto, "ubicacion_id": datos.ubicacion,
        "tipo_movimiento_id": datos.ent_compra, "cantidad": "10",
    })
    assert r.status_code == 422
    assert "lote_id" in r.json()["detail"]


def test_salida_fefo_endpoint_devuelve_lista(cliente, datos, sesion):
    lote = Lote(
        producto_id=datos.producto, codigo_lote="L-A", cantidad_inicial=Decimal("50"),
        fecha_vencimiento=HOY + timedelta(days=30),
    )
    sesion.add(lote)
    sesion.flush()
    _stock(sesion, producto_id=datos.producto, ubicacion_id=datos.ubicacion,
           lote_id=lote.id, cantidad=Decimal("50"))

    r = cliente().post("/api/v1/movimientos/salida-fefo", json={
        "producto_id": datos.producto, "ubicacion_id": datos.ubicacion,
        "tipo_movimiento_id": datos.sal_venta, "cantidad": "20",
    })
    assert r.status_code == 201
    cuerpo = r.json()
    assert isinstance(cuerpo, list)
    assert len(cuerpo) == 1
    assert cuerpo[0]["cantidad"] == "20.00"


# ═══════════════════════ Abrir una caja ═══════════════════════

def test_abrir_una_caja_la_convierte_en_unidades(sesion, datos):
    """El stock pasa de N cajas a N-1 cajas + unidades del mismo lote."""
    lote = registrar_produccion(
        sesion, producto_id=datos.producto, ubicacion_id=datos.ubicacion,
        cantidad=Decimal("10"), fecha_produccion=date.today(),
        fecha_vencimiento=date.today() + timedelta(days=365), usuario_id=datos.usuario,
    )

    resultado = abrir_caja(
        sesion, lote_id=lote.id, ubicacion_id=datos.ubicacion, usuario_id=datos.usuario,
    )

    assert resultado["cajas_abiertas"] == 1
    # 48 unidades por caja: es lo que define el empaque del producto.
    assert resultado["unidades_obtenidas"] == 48

    # Dos filas del kardex, no una: cada una con su unidad de medida.
    movimientos = sesion.scalars(
        select(MovimientoInventario).where(
            MovimientoInventario.documento_ref == resultado["documento_ref"]
        )
    ).all()
    assert len(movimientos) == 2
    assert {(int(m.cantidad), m.unidades) for m in movimientos} == {(1, 0), (0, 48)}


def test_no_se_puede_abrir_una_caja_de_un_producto_sin_empaque(sesion, datos):
    """Sin `unidades_por_caja` no se sabe en cuántas unidades se convierte."""
    lote = registrar_produccion(
        sesion, producto_id=datos.producto, ubicacion_id=datos.ubicacion,
        cantidad=Decimal("5"), fecha_produccion=date.today(),
        fecha_vencimiento=date.today() + timedelta(days=365), usuario_id=datos.usuario,
    )
    producto = sesion.get(Producto, datos.producto)
    producto.unidades_por_caja = None
    sesion.commit()

    with pytest.raises(ReferenciaInvalida, match="unidades por"):
        abrir_caja(
            sesion, lote_id=lote.id, ubicacion_id=datos.ubicacion, usuario_id=datos.usuario,
        )


def test_abrir_cero_cajas_no_tiene_sentido(sesion, datos):
    lote = registrar_produccion(
        sesion, producto_id=datos.producto, ubicacion_id=datos.ubicacion,
        cantidad=Decimal("5"), fecha_produccion=date.today(),
        fecha_vencimiento=date.today() + timedelta(days=365), usuario_id=datos.usuario,
    )
    with pytest.raises(ReferenciaInvalida):
        abrir_caja(
            sesion, lote_id=lote.id, ubicacion_id=datos.ubicacion,
            usuario_id=datos.usuario, cajas=0,
        )


# ═════════ Producción con varios productos (una sola corrida) ═════════

def test_una_corrida_crea_un_lote_por_producto(sesion, datos):
    """Dos productos producidos el mismo día son dos lotes: cada uno vence
    distinto y el FEFO trabaja por producto."""
    referencia, lotes = registrar_produccion_multiple(
        sesion,
        ubicacion_id=datos.ubicacion,
        fecha_produccion=HOY,
        lineas=[
            LineaProduccion(datos.producto, Decimal("120"), HOY + timedelta(days=730)),
            LineaProduccion(datos.producto_sin_lote, Decimal("45"), HOY + timedelta(days=365)),
        ],
        usuario_id=datos.usuario,
    )
    assert len(lotes) == 2
    assert {lote.producto_id for lote in lotes} == {datos.producto, datos.producto_sin_lote}
    # Pero comparten la referencia que los reagrupa como una sola jornada.
    assert all(lote.referencia_produccion == referencia for lote in lotes)
    assert referencia.startswith(f"PROD-{HOY:%Y%m%d}-")


def test_cada_producto_conserva_su_propio_vencimiento(sesion, datos):
    _, lotes = registrar_produccion_multiple(
        sesion,
        ubicacion_id=datos.ubicacion,
        fecha_produccion=HOY,
        lineas=[
            LineaProduccion(datos.producto, Decimal("10"), HOY + timedelta(days=730)),
            LineaProduccion(datos.producto_sin_lote, Decimal("10"), HOY + timedelta(days=365)),
        ],
        usuario_id=datos.usuario,
    )
    vencimientos = {lote.producto_id: lote.fecha_vencimiento for lote in lotes}
    assert vencimientos[datos.producto] == HOY + timedelta(days=730)
    assert vencimientos[datos.producto_sin_lote] == HOY + timedelta(days=365)


def test_la_corrida_deja_una_entrada_de_kardex_por_producto(sesion, datos):
    referencia, _ = registrar_produccion_multiple(
        sesion,
        ubicacion_id=datos.ubicacion,
        fecha_produccion=HOY,
        lineas=[
            LineaProduccion(datos.producto, Decimal("120")),
            LineaProduccion(datos.producto_sin_lote, Decimal("45")),
        ],
        usuario_id=datos.usuario,
    )
    movimientos = sesion.scalars(select(MovimientoInventario)).all()
    assert len(movimientos) == 2
    assert {m.documento_ref for m in movimientos} == {referencia}
    assert sorted(m.cantidad for m in movimientos) == [Decimal("45"), Decimal("120")]


def test_dos_corridas_el_mismo_dia_llevan_referencias_distintas(sesion, datos):
    primera, _ = registrar_produccion_multiple(
        sesion, ubicacion_id=datos.ubicacion, fecha_produccion=HOY,
        lineas=[LineaProduccion(datos.producto, Decimal("10"))],
        usuario_id=datos.usuario,
    )
    segunda, _ = registrar_produccion_multiple(
        sesion, ubicacion_id=datos.ubicacion, fecha_produccion=HOY,
        lineas=[LineaProduccion(datos.producto, Decimal("10"))],
        usuario_id=datos.usuario,
    )
    assert primera != segunda
    assert segunda.endswith("-002")


def test_rechaza_el_mismo_producto_dos_veces(sesion, datos):
    with pytest.raises(ReferenciaInvalida, match="repetidos"):
        registrar_produccion_multiple(
            sesion, ubicacion_id=datos.ubicacion, fecha_produccion=HOY,
            lineas=[
                LineaProduccion(datos.producto, Decimal("10")),
                LineaProduccion(datos.producto, Decimal("5")),
            ],
            usuario_id=datos.usuario,
        )


def test_si_un_producto_falla_no_entra_ninguno(sesion, datos):
    """La corrida es atómica: un id inexistente deshace todo."""
    with pytest.raises(ReferenciaInvalida):
        registrar_produccion_multiple(
            sesion, ubicacion_id=datos.ubicacion, fecha_produccion=HOY,
            lineas=[
                LineaProduccion(datos.producto, Decimal("10")),
                LineaProduccion(999999, Decimal("5")),
            ],
            usuario_id=datos.usuario,
        )
    sesion.rollback()
    assert sesion.scalars(select(MovimientoInventario)).all() == []


def test_rechaza_cajas_con_decimales(sesion, datos):
    with pytest.raises(ReferenciaInvalida, match="enteros"):
        registrar_produccion_multiple(
            sesion, ubicacion_id=datos.ubicacion, fecha_produccion=HOY,
            lineas=[LineaProduccion(datos.producto, Decimal("10.5"))],
            usuario_id=datos.usuario,
        )


def test_endpoint_registra_la_corrida_completa(cliente, datos):
    respuesta = cliente().post(
        "/api/v1/lotes/produccion",
        json={
            "ubicacion_id": datos.ubicacion,
            "fecha_produccion": HOY.isoformat(),
            "lineas": [
                {"producto_id": datos.producto, "cantidad": "120"},
                {"producto_id": datos.producto_sin_lote, "cantidad": "45"},
            ],
        },
    )
    assert respuesta.status_code == 201
    cuerpo = respuesta.json()
    assert len(cuerpo["lotes"]) == 2
    assert all(
        lote["referencia_produccion"] == cuerpo["referencia"] for lote in cuerpo["lotes"]
    )


def test_endpoint_filtra_los_lotes_de_una_corrida(cliente, datos):
    creada = cliente().post(
        "/api/v1/lotes/produccion",
        json={
            "ubicacion_id": datos.ubicacion,
            "fecha_produccion": HOY.isoformat(),
            "lineas": [{"producto_id": datos.producto, "cantidad": "120"}],
        },
    ).json()

    lotes = cliente().get(
        "/api/v1/lotes", params={"referencia_produccion": creada["referencia"]}
    ).json()
    assert [lote["codigo_lote"] for lote in lotes] == [creada["lotes"][0]["codigo_lote"]]
