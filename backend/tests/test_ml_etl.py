"""Pruebas de app/ml/etl.py::construir_demanda_historica — RF08.

Qué se prueba aquí
───────────────────
1. Que solo se cuenten movimientos `SAL_VENTA` como demanda — una merma
   (`SAL_MERMA`) no debe sumar, aunque también sea una salida (`naturaleza='-'`).
2. Que los movimientos de una misma semana ISO se agreguen (sumen), no que
   quede solo el último.
3. Que el upsert SOBRESCRIBA una fila existente de `demanda_historica` —
   típicamente `CARGA_INICIAL`— en vez de duplicarla, y que la deje en
   `origen='SISTEMA'`: el dato real del kardex reemplaza al estimado.
4. Que la rejilla sea COMPLETA: una semana sin venta entre dos semanas con
   venta debe aparecer como fila con `cantidad_demandada=0`, no ausente. Los
   ceros son información (65,9 % de la serie histórica lo son), no huecos.
"""
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.semanas import semana_iso_de
from app.ml.etl import construir_demanda_historica
from app.models import (
    Almacen,
    Base,
    DemandaHistorica,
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

TABLAS = [
    Rol.__table__,
    Usuario.__table__,
    Familia.__table__,
    Especie.__table__,
    UnidadMedida.__table__,
    Almacen.__table__,
    Ubicacion.__table__,
    Producto.__table__,
    TipoMovimiento.__table__,
    MovimientoInventario.__table__,
    DemandaHistorica.__table__,
]

# Lunes fijo y conocido, para que su semana ISO sea reproducible.
LUNES = datetime(2026, 3, 2, 10, 0, tzinfo=timezone.utc)  # noqa: UP017 — 2026-W10
SEMANA_LUNES = semana_iso_de(LUNES.date())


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
    sesion.add_all([fam, esp, uni, alm])
    sesion.flush()

    ub = Ubicacion(almacen_id=alm.id, codigo_qr="UB-A01", zona="A")
    venta = TipoMovimiento(codigo="SAL_VENTA", nombre="Salida por venta", naturaleza="-")
    merma = TipoMovimiento(codigo="SAL_MERMA", nombre="Merma", naturaleza="-")
    sesion.add_all([ub, venta, merma])
    sesion.flush()

    producto = Producto(
        codigo_sku="FIL-C", nombre="Filete de caballa", familia_id=fam.id, especie_id=esp.id,
        unidad_id=uni.id, stock_minimo=Decimal("10"), stock_maximo=Decimal("100"),
        unidades_por_caja=48, activo=True,
    )
    sesion.add(producto)
    sesion.flush()

    return SimpleNamespace(
        producto=producto.id, ubicacion=ub.id, venta=venta.id, merma=merma.id,
    )


def _movimiento(producto_id, ubicacion_id, tipo_id, cantidad, fecha):
    return MovimientoInventario(
        uuid_operacion=uuid.uuid4(), producto_id=producto_id, ubicacion_id=ubicacion_id,
        tipo_movimiento_id=tipo_id, usuario_id=1, cantidad=Decimal(str(cantidad)),
        fecha_movimiento=fecha,
    )


def test_ignora_movimientos_que_no_son_venta(sesion, datos):
    sesion.add(_movimiento(datos.producto, datos.ubicacion, datos.venta, 30, LUNES))
    sesion.add(_movimiento(datos.producto, datos.ubicacion, datos.merma, 999, LUNES))
    sesion.commit()

    resultado = construir_demanda_historica(sesion)

    assert len(resultado) == 1
    assert resultado.iloc[0]["cantidad_demandada"] == pytest.approx(30.0)


def test_agrega_varios_movimientos_de_la_misma_semana(sesion, datos):
    otro_dia = LUNES + timedelta(days=2)
    sesion.add(_movimiento(datos.producto, datos.ubicacion, datos.venta, 30, LUNES))
    sesion.add(_movimiento(datos.producto, datos.ubicacion, datos.venta, 12, otro_dia))
    sesion.commit()

    resultado = construir_demanda_historica(sesion)

    assert len(resultado) == 1
    assert resultado.iloc[0]["cantidad_demandada"] == pytest.approx(42.0)
    assert resultado.iloc[0]["anio"] == SEMANA_LUNES.anio
    assert resultado.iloc[0]["semana_iso"] == SEMANA_LUNES.semana


def test_sin_ventas_devuelve_vacio_sin_reventar(sesion, datos):
    sesion.add(_movimiento(datos.producto, datos.ubicacion, datos.merma, 50, LUNES))
    sesion.commit()

    resultado = construir_demanda_historica(sesion)
    assert resultado.empty


def test_rejilla_completa_incluye_semanas_sin_venta_como_cero(sesion, datos):
    # Venta en semana N y en semana N+2: la semana N+1, sin ningún movimiento,
    # debe aparecer igual, con cantidad_demandada=0 — no puede faltar.
    dos_semanas_despues = LUNES + timedelta(days=14)
    sesion.add(_movimiento(datos.producto, datos.ubicacion, datos.venta, 30, LUNES))
    sesion.add(_movimiento(datos.producto, datos.ubicacion, datos.venta, 50, dos_semanas_despues))
    sesion.commit()

    resultado = construir_demanda_historica(sesion)

    assert len(resultado) == 3  # semana N, N+1 (hueco) y N+2
    semanas = sorted(resultado["semana_iso"].tolist())
    assert semanas == [SEMANA_LUNES.semana, SEMANA_LUNES.semana + 1, SEMANA_LUNES.semana + 2]

    fila_hueco = resultado[resultado["semana_iso"] == SEMANA_LUNES.semana + 1].iloc[0]
    assert fila_hueco["cantidad_demandada"] == pytest.approx(0.0)


def test_rejilla_no_se_extiende_mas_alla_de_la_primera_y_ultima_venta(sesion, datos):
    # Sin ventas antes de la primera ni después de la última: el grid no
    # "inventa" historia fuera del rango real observado.
    dos_semanas_despues = LUNES + timedelta(days=14)
    sesion.add(_movimiento(datos.producto, datos.ubicacion, datos.venta, 30, LUNES))
    sesion.add(_movimiento(datos.producto, datos.ubicacion, datos.venta, 50, dos_semanas_despues))
    sesion.commit()

    resultado = construir_demanda_historica(sesion)

    assert resultado["semana_iso"].min() == SEMANA_LUNES.semana
    assert resultado["semana_iso"].max() == SEMANA_LUNES.semana + 2


def test_upsert_sobrescribe_carga_inicial_y_no_duplica(sesion, datos):
    sesion.add(DemandaHistorica(
        producto_id=datos.producto, anio=SEMANA_LUNES.anio, semana_iso=SEMANA_LUNES.semana,
        cantidad_demandada=Decimal("999"), origen="CARGA_INICIAL",
    ))
    sesion.commit()

    sesion.add(_movimiento(datos.producto, datos.ubicacion, datos.venta, 42, LUNES))
    sesion.commit()

    construir_demanda_historica(sesion)
    sesion.commit()

    filas = sesion.scalars(
        select(DemandaHistorica).where(
            DemandaHistorica.producto_id == datos.producto,
            DemandaHistorica.anio == SEMANA_LUNES.anio,
            DemandaHistorica.semana_iso == SEMANA_LUNES.semana,
        )
    ).all()

    assert len(filas) == 1  # sobrescribió, no duplicó
    assert filas[0].origen == "SISTEMA"
    assert filas[0].cantidad_demandada == Decimal("42.00")


def test_las_ventas_por_unidad_suelta_tambien_son_demanda(sesion, datos):
    """Regresión: la demanda se leía solo de `cantidad` (cajas), así que las
    ventas al detalle —que llevan `cantidad = 0`— contaban como cero y el
    modelo subestimaba los productos que más se venden sueltos."""
    movimiento = _movimiento(datos.producto, datos.ubicacion, datos.venta, 0, LUNES)
    movimiento.unidades = 24  # media caja de 48
    sesion.add(movimiento)
    sesion.commit()

    resultado = construir_demanda_historica(sesion)

    assert len(resultado) == 1
    assert resultado.iloc[0]["cantidad_demandada"] == pytest.approx(0.5)


def test_suma_cajas_y_unidades_de_la_misma_semana(sesion, datos):
    sesion.add(_movimiento(datos.producto, datos.ubicacion, datos.venta, 3, LUNES))
    suelta = _movimiento(datos.producto, datos.ubicacion, datos.venta, 0, LUNES)
    suelta.unidades = 48  # una caja entera vendida lata a lata
    sesion.add(suelta)
    sesion.commit()

    resultado = construir_demanda_historica(sesion)

    assert resultado.iloc[0]["cantidad_demandada"] == pytest.approx(4.0)


def test_todos_los_productos_llegan_hasta_la_ultima_semana_con_datos(sesion, datos):
    # Un producto que dejó de venderse sigue sumando semanas en cero hasta la
    # última semana observada en el kardex: si no, se pronosticaba su pasado.
    base = sesion.get(Producto, datos.producto)
    otro = Producto(
        codigo_sku="FIL-OTRO", nombre="Otro", familia_id=base.familia_id,
        especie_id=base.especie_id, unidad_id=base.unidad_id,
        stock_minimo=Decimal("1"), activo=True,
    )
    sesion.add(otro)
    sesion.flush()
    tres_semanas_despues = LUNES + timedelta(days=21)
    sesion.add(_movimiento(datos.producto, datos.ubicacion, datos.venta, 30, LUNES))
    sesion.add(_movimiento(otro.id, datos.ubicacion, datos.venta, 10, tres_semanas_despues))
    sesion.commit()

    resultado = construir_demanda_historica(sesion)
    serie = resultado[resultado["producto_id"] == datos.producto]

    assert serie["semana_iso"].max() == SEMANA_LUNES.semana + 3
    assert serie["cantidad_demandada"].tolist() == [30.0, 0.0, 0.0, 0.0]
