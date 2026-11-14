"""Pruebas de app/ml/predict.py — RF08 · RF09 · RF10.

Qué se prueba aquí y qué NO
───────────────────────────
Estas pruebas cubren `recalcular_rop` y `generar_sugerencias` con SQLite en
memoria, insertando `PrediccionDemanda`/`DemandaHistorica`/`StockActual` a
mano, como si el job diario ya hubiera corrido `ejecutar()` hasta ese punto.
`ejecutar()` completo (carga de artefacto, predicción, orquestación) se
cubre en tests/test_ml_pipeline.py con datos sintéticos reales entrenados de
punta a punta; aquí se prueba la lógica de negocio en aislamiento, insertando
`PrediccionDemanda` a mano.

Desde el Bloque C del Plan de Fase 2, `productos.lead_time_dias` es
NULL-able: NULL ya no cae en un default fijo (7), sino en la cascada de
`inferir_lead_time` (MANUAL → INFERIDO → HEREDADO → DEFECTO). Estas pruebas
cubren los cuatro orígenes, además del ROP/nivel objetivo resultante.
"""
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.ml.predict import generar_sugerencias, inferir_lead_time, recalcular_rop
from app.models import (
    Almacen,
    Base,
    DemandaHistorica,
    Especie,
    Familia,
    ModeloML,
    MovimientoInventario,
    ParametroROP,
    PrediccionDemanda,
    Producto,
    Rol,
    StockActual,
    SugerenciaReabastecimiento,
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
    ModeloML.__table__,
    PrediccionDemanda.__table__,
    ParametroROP.__table__,
    StockActual.__table__,
    SugerenciaReabastecimiento.__table__,
]

# Semana ISO fija y conocida, igual convención que tests/test_kpi.py.
ANIO = 2026
SEMANA = 10
HOY = date.fromisocalendar(ANIO, SEMANA, 1)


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
    fam = Familia(codigo="FIL", nombre="FILETE")
    esp = Especie(codigo="CAB", nombre="Caballa")
    uni = UnidadMedida(nombre="Caja", abreviatura="CJA")
    alm = Almacen(codigo="ALM", nombre="Principal")
    rol = Rol(nombre="administrador")
    sesion.add_all([fam, esp, uni, alm, rol])
    sesion.flush()

    ub = Ubicacion(almacen_id=alm.id, codigo_qr="UB-A01", zona="A")
    usuario = Usuario(
        rol_id=rol.id, username="admin", email="admin@x.pe",
        password_hash="x", nombres="Admin", activo=True,
    )
    ent_produccion = TipoMovimiento(
        codigo="ENT_PRODUCCION", nombre="Entrada por producción",
        naturaleza="+", afecta_costo=True,
    )
    sesion.add_all([ub, usuario, ent_produccion])
    sesion.flush()

    # Sin lead_time_dias explícito: sin historia de producción, cae en DEFECTO.
    producto_default = Producto(
        codigo_sku="FIL-C", nombre="Filete de caballa", familia_id=fam.id, especie_id=esp.id,
        unidad_id=uni.id, stock_minimo=Decimal("50"), activo=True,
    )
    # lead_time_dias explícito: siempre MANUAL, sin importar la historia.
    producto_custom = Producto(
        codigo_sku="FIL-D", nombre="Filete de dorado", familia_id=fam.id, especie_id=esp.id,
        unidad_id=uni.id, stock_minimo=Decimal("50"), lead_time_dias=21, activo=True,
    )
    sesion.add_all([producto_default, producto_custom])
    sesion.flush()

    modelo = ModeloML(nombre="modelo_prueba", algoritmo="naive", version=1, activo=True)
    sesion.add(modelo)
    sesion.flush()

    # Historia REAL constante -> sigma_d = 0, para que punto_reorden se pueda
    # verificar a mano sin el término de stock de seguridad.
    for semana in range(SEMANA - 4, SEMANA):
        sesion.add(DemandaHistorica(
            producto_id=producto_default.id, anio=ANIO, semana_iso=semana,
            cantidad_demandada=Decimal("100"), origen="SISTEMA",
        ))
        sesion.add(DemandaHistorica(
            producto_id=producto_custom.id, anio=ANIO, semana_iso=semana,
            cantidad_demandada=Decimal("100"), origen="SISTEMA",
        ))

    # Predicción vigente para la semana de "hoy": demanda semanal = 140.
    sesion.add(PrediccionDemanda(
        producto_id=producto_default.id, modelo_id=modelo.id, anio=ANIO, semana_iso=SEMANA,
        demanda_predicha=Decimal("140"),
    ))
    sesion.add(PrediccionDemanda(
        producto_id=producto_custom.id, modelo_id=modelo.id, anio=ANIO, semana_iso=SEMANA,
        demanda_predicha=Decimal("140"),
    ))
    sesion.commit()

    return SimpleNamespace(
        ubicacion=ub.id, producto_default=producto_default.id, producto_custom=producto_custom.id,
        modelo=modelo.id, familia=fam.id, tipo_produccion=ent_produccion.id, usuario=usuario.id,
    )


def _produccion(sesion, *, producto_id, ubicacion_id, tipo_id, usuario_id, fecha, uuid_suf):
    import uuid as uuid_pkg

    sesion.add(MovimientoInventario(
        uuid_operacion=uuid_pkg.uuid5(uuid_pkg.NAMESPACE_OID, uuid_suf),
        producto_id=producto_id, ubicacion_id=ubicacion_id, tipo_movimiento_id=tipo_id,
        usuario_id=usuario_id, cantidad=Decimal("100"), fecha_movimiento=fecha,
    ))


# ═══════════════════════ inferir_lead_time (cascada) ═══════════════════════

def test_manual_gana_aunque_haya_historia():
    import numpy as np

    from app.models import Producto as ProductoModelo

    producto = ProductoModelo(lead_time_dias=30)
    resultado = inferir_lead_time(producto, np.array([5.0, 6.0, 7.0]), None)
    assert resultado.origen == "MANUAL"
    assert resultado.dias == 30
    assert resultado.dispersion is None


def test_inferido_con_al_menos_tres_intervalos():
    import numpy as np

    from app.models import Producto as ProductoModelo

    producto = ProductoModelo(lead_time_dias=None)
    resultado = inferir_lead_time(producto, np.array([10.0, 12.0, 14.0, 20.0]), None)
    assert resultado.origen == "INFERIDO"
    assert resultado.dias == round(float(np.percentile([10.0, 12.0, 14.0, 20.0], 75)))
    assert resultado.dispersion is not None


def test_heredado_cuando_falta_historia_propia():
    import numpy as np

    from app.models import Producto as ProductoModelo

    producto = ProductoModelo(lead_time_dias=None)
    resultado = inferir_lead_time(
        producto, np.array([]), np.array([9.0, 10.0, 11.0])
    )
    assert resultado.origen == "HEREDADO"


def test_defecto_sin_historia_ni_propia_ni_de_familia():
    from app.models import Producto as ProductoModelo

    producto = ProductoModelo(lead_time_dias=None)
    resultado = inferir_lead_time(producto, None, None)
    assert resultado.origen == "DEFECTO"
    assert resultado.dias == settings.lead_time_defecto_dias
    assert resultado.dispersion is None


def test_defecto_con_menos_del_minimo_de_intervalos():
    import numpy as np

    from app.models import Producto as ProductoModelo

    producto = ProductoModelo(lead_time_dias=None)
    resultado = inferir_lead_time(producto, np.array([10.0, 12.0]), None)
    assert resultado.origen == "DEFECTO"


# ═══════════════════════ recalcular_rop ═══════════════════════

def test_sin_historia_de_produccion_usa_defecto(sesion, datos):
    recalcular_rop(sesion, hoy=HOY)

    fila = sesion.scalar(
        select(ParametroROP).where(ParametroROP.producto_id == datos.producto_default)
    )
    # d_hat = 140/7 = 20; LT=14 (defecto, sin historia); SS=0 -> ROP = 20*14 = 280
    assert fila.origen_lead_time == "DEFECTO"
    assert fila.lead_time_dias == settings.lead_time_defecto_dias
    assert fila.demanda_diaria_estimada == Decimal("20.0000")
    assert fila.punto_reorden == Decimal("280.00")


def test_usa_lead_time_explicito_del_producto(sesion, datos):
    recalcular_rop(sesion, hoy=HOY)

    fila = sesion.scalar(
        select(ParametroROP).where(ParametroROP.producto_id == datos.producto_custom)
    )
    # d_hat = 140/7 = 20; LT=21 (explícito, MANUAL); SS=0 -> ROP = 20*21 = 420
    assert fila.origen_lead_time == "MANUAL"
    assert fila.lead_time_dias == 21
    assert fila.punto_reorden == Decimal("420.00")


def test_infiere_lead_time_de_la_cadencia_de_produccion(sesion, datos):
    # Cuatro entradas ENT_PRODUCCION del producto_default, cada 10 días:
    # LEAD_TIME_MIN_INTERVALOS exige al menos 3 INTERVALOS (no entradas), y
    # 4 fechas producen 3 intervalos.
    base = date(2026, 1, 1)
    for i, dias in enumerate((0, 10, 20, 30)):
        _produccion(
            sesion, producto_id=datos.producto_default, ubicacion_id=datos.ubicacion,
            tipo_id=datos.tipo_produccion, usuario_id=datos.usuario,
            fecha=base + timedelta(days=dias), uuid_suf=f"prod-{i}",
        )
    sesion.commit()

    recalcular_rop(sesion, hoy=HOY)

    fila = sesion.scalar(
        select(ParametroROP).where(ParametroROP.producto_id == datos.producto_default)
    )
    assert fila.origen_lead_time == "INFERIDO"
    assert fila.lead_time_dias == 10  # p75 de [10, 10] = 10
    assert fila.dispersion_lead_time is not None


def test_calcula_nivel_objetivo(sesion, datos):
    recalcular_rop(sesion, hoy=HOY)

    fila = sesion.scalar(
        select(ParametroROP).where(ParametroROP.producto_id == datos.producto_default)
    )
    # d_hat=20, LT=14 (defecto), cobertura=14 (defecto) -> S = 20*(14+14) = 560
    assert fila.nivel_objetivo == Decimal(str(20 * (14 + settings.cobertura_objetivo_dias)))


def test_recalcular_es_upsert_no_duplica(sesion, datos):
    recalcular_rop(sesion, hoy=HOY)
    recalcular_rop(sesion, hoy=HOY)

    filas = sesion.scalars(
        select(ParametroROP).where(ParametroROP.producto_id == datos.producto_default)
    ).all()
    assert len(filas) == 1


def test_sin_prediccion_vigente_no_revienta(sesion, datos):
    # "Hoy" muy en el futuro: la única predicción sembrada ya quedó en el
    # pasado. No debe lanzar excepción, solo no calcular nada.
    futuro_lejano = date.fromisocalendar(ANIO + 1, 30, 1)
    recalcular_rop(sesion, hoy=futuro_lejano)

    assert sesion.scalar(select(ParametroROP)) is None


# ═══════════════════════ generar_sugerencias ═══════════════════════

def _con_stock(sesion, producto_id: int, ubicacion_id: int, cantidad: Decimal) -> None:
    sesion.add(StockActual(producto_id=producto_id, ubicacion_id=ubicacion_id, cantidad=cantidad))
    sesion.commit()


def test_genera_sugerencia_cuando_stock_cae_al_rop_o_menos(sesion, datos):
    recalcular_rop(sesion, hoy=HOY)  # ROP del producto_default queda en 280
    _con_stock(sesion, datos.producto_default, datos.ubicacion, Decimal("50"))

    generar_sugerencias(sesion)

    filas = sesion.scalars(
        select(SugerenciaReabastecimiento).where(
            SugerenciaReabastecimiento.producto_id == datos.producto_default
        )
    ).all()
    assert len(filas) == 1
    assert filas[0].estado == "PENDIENTE"
    assert filas[0].stock_actual_momento == Decimal("50")
    # nivel_objetivo=560, stock=50 -> sugerido = 510
    assert filas[0].cantidad_sugerida == Decimal("510.00")


def test_nivel_objetivo_se_capa_con_stock_maximo_manual(sesion, datos):
    producto = sesion.get(Producto, datos.producto_default)
    producto.stock_maximo = Decimal("300")  # anulación manual por debajo del objetivo (560)
    sesion.commit()

    recalcular_rop(sesion, hoy=HOY)
    _con_stock(sesion, datos.producto_default, datos.ubicacion, Decimal("50"))

    generar_sugerencias(sesion)

    fila = sesion.scalar(
        select(SugerenciaReabastecimiento).where(
            SugerenciaReabastecimiento.producto_id == datos.producto_default
        )
    )
    assert fila.cantidad_sugerida == Decimal("250.00")  # 300 - 50


def test_sugerencia_incluye_demanda_predicha_y_fecha_propuesta(sesion, datos):
    # producto_default: d_hat=20/día, LT=14 (defecto) -> demanda semanal = 140.
    recalcular_rop(sesion, hoy=HOY)
    _con_stock(sesion, datos.producto_default, datos.ubicacion, Decimal("50"))

    generar_sugerencias(sesion, hoy=HOY)

    fila = sesion.scalar(
        select(SugerenciaReabastecimiento).where(
            SugerenciaReabastecimiento.producto_id == datos.producto_default
        )
    )
    assert fila.demanda_predicha_momento == Decimal("140.00")
    assert fila.fecha_propuesta == HOY + timedelta(days=settings.lead_time_defecto_dias)


def test_no_genera_sugerencia_cuando_stock_supera_el_nivel_objetivo(sesion, datos):
    recalcular_rop(sesion, hoy=HOY)
    _con_stock(sesion, datos.producto_default, datos.ubicacion, Decimal("999"))

    generar_sugerencias(sesion)

    assert sesion.scalar(
        select(SugerenciaReabastecimiento).where(
            SugerenciaReabastecimiento.producto_id == datos.producto_default
        )
    ) is None


def test_no_duplica_sugerencia_pendiente(sesion, datos):
    recalcular_rop(sesion, hoy=HOY)
    _con_stock(sesion, datos.producto_default, datos.ubicacion, Decimal("50"))

    generar_sugerencias(sesion)
    generar_sugerencias(sesion)  # corre el job "dos veces" sin decisión de por medio

    filas = sesion.scalars(
        select(SugerenciaReabastecimiento).where(
            SugerenciaReabastecimiento.producto_id == datos.producto_default
        )
    ).all()
    assert len(filas) == 1


def test_genera_nueva_sugerencia_tras_decidir_la_anterior(sesion, datos):
    recalcular_rop(sesion, hoy=HOY)
    _con_stock(sesion, datos.producto_default, datos.ubicacion, Decimal("50"))

    generar_sugerencias(sesion)
    primera = sesion.scalar(select(SugerenciaReabastecimiento))
    primera.estado = "APROBADA"
    sesion.commit()

    generar_sugerencias(sesion)

    filas = sesion.scalars(
        select(SugerenciaReabastecimiento).where(
            SugerenciaReabastecimiento.producto_id == datos.producto_default
        )
    ).all()
    assert len(filas) == 2
    assert sum(1 for f in filas if f.estado == "PENDIENTE") == 1


def test_stock_suma_todas_las_ubicaciones(sesion, datos):
    # stock_actual está indexado por (producto_id, ubicacion_id): dos
    # ubicaciones con poco stock cada una deben sumarse, no compararse por separado.
    recalcular_rop(sesion, hoy=HOY)  # nivel_objetivo=560

    ub2 = Ubicacion(almacen_id=1, codigo_qr="UB-A02", zona="A")
    sesion.add(ub2)
    sesion.commit()

    _con_stock(sesion, datos.producto_default, datos.ubicacion, Decimal("300"))
    _con_stock(sesion, datos.producto_default, ub2.id, Decimal("300"))
    # Suma = 600 > nivel objetivo (560): NO debería generar sugerencia.

    generar_sugerencias(sesion)

    assert sesion.scalar(
        select(SugerenciaReabastecimiento).where(
            SugerenciaReabastecimiento.producto_id == datos.producto_default
        )
    ) is None
