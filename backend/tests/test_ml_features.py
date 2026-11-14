"""Pruebas de app/ml/features.py — RF08.

Qué se prueba aquí
───────────────────
Que los lags y medias móviles se calculen POR PRODUCTO, sin fuga de
información: el lag de una semana debe ser exactamente el valor de la semana
anterior de ESE MISMO producto, nunca el de otro (aunque el otro producto
tenga una demanda mucho más grande, para que una mezcla accidental sea
imposible de no notar), y nunca debe "ver" su propio valor de la semana
actual (eso sería fuga del propio target).

Dataset conocido: dos productos, 5 semanas cada uno.
  Producto A (semanas 1..5): 10, 20, 30, 40, 50
  Producto B (semanas 1..5): 100, 200, 300, 400, 500  (orden de magnitud
  distinto a propósito: si un lag de A saliera con un valor de B, saltaría
  a la vista de inmediato).

Un tercer producto C, con huecos de demanda cero a propósito, cubre
`semanas_desde_ultima_venta` (demanda intermitente):
  Producto C (semanas 1..6): 10, 0, 0, 5, 0, 20
  Rachas esperadas de "semanas sin venta ANTES de esta fila":
    semana 1: NaN (no hay semana anterior)
    semana 2: 0   (la semana 1 tuvo venta)
    semana 3: 1   (la semana 2, sin venta)
    semana 4: 2   (semanas 2 y 3, sin venta)
    semana 5: 0   (la semana 4 tuvo venta)
    semana 6: 1   (la semana 5, sin venta)
"""
from decimal import Decimal
from types import SimpleNamespace

import pandas as pd
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.ml.features import FEATURES, construir_features, construir_features_horizonte
from app.models import (
    Base,
    DemandaHistorica,
    Especie,
    Familia,
    FeatureDemanda,
    MovimientoInventario,
    Producto,
    TipoMovimiento,
    UnidadMedida,
)

TABLAS = [
    Familia.__table__,
    Especie.__table__,
    UnidadMedida.__table__,
    Producto.__table__,
    DemandaHistorica.__table__,
    FeatureDemanda.__table__,
    TipoMovimiento.__table__,
    MovimientoInventario.__table__,
]

ANIO = 2026
VALORES_A = [10, 20, 30, 40, 50]
VALORES_B = [100, 200, 300, 400, 500]
VALORES_C = [10, 0, 0, 5, 0, 20]
RACHAS_ESPERADAS_C = {1: None, 2: 0, 3: 1, 4: 2, 5: 0, 6: 1}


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
    sesion.add_all([fam, esp, uni])
    sesion.flush()

    producto_a = Producto(
        codigo_sku="FIL-A", nombre="Producto A", familia_id=fam.id, especie_id=esp.id,
        unidad_id=uni.id, stock_minimo=Decimal("10"), stock_maximo=Decimal("100"), activo=True,
    )
    producto_b = Producto(
        codigo_sku="FIL-B", nombre="Producto B", familia_id=fam.id, especie_id=esp.id,
        unidad_id=uni.id, stock_minimo=Decimal("10"), stock_maximo=Decimal("100"), activo=True,
    )
    producto_c = Producto(
        codigo_sku="FIL-C", nombre="Producto C (intermitente)", familia_id=fam.id,
        especie_id=esp.id, unidad_id=uni.id, stock_minimo=Decimal("10"),
        stock_maximo=Decimal("100"), activo=True,
    )
    sesion.add_all([producto_a, producto_b, producto_c])
    sesion.flush()

    for semana, valor in enumerate(VALORES_A, start=1):
        sesion.add(DemandaHistorica(
            producto_id=producto_a.id, anio=ANIO, semana_iso=semana,
            cantidad_demandada=Decimal(valor), origen="SISTEMA",
        ))
    for semana, valor in enumerate(VALORES_B, start=1):
        sesion.add(DemandaHistorica(
            producto_id=producto_b.id, anio=ANIO, semana_iso=semana,
            cantidad_demandada=Decimal(valor), origen="SISTEMA",
        ))
    for semana, valor in enumerate(VALORES_C, start=1):
        sesion.add(DemandaHistorica(
            producto_id=producto_c.id, anio=ANIO, semana_iso=semana,
            cantidad_demandada=Decimal(valor), origen="SISTEMA",
        ))
    sesion.commit()

    return SimpleNamespace(
        producto_a=producto_a.id, producto_b=producto_b.id, producto_c=producto_c.id,
        familia=fam.id, especie=esp.id,
    )


def _fila(df, producto_id: int, semana: int):
    coincidencias = df[(df["producto_id"] == producto_id) & (df["semana_iso"] == semana)]
    assert len(coincidencias) == 1, f"esperaba una fila para producto={producto_id} semana={semana}"
    return coincidencias.iloc[0]


# ═══════════════════════ construir_features ═══════════════════════

def test_target_es_la_demanda_de_esa_misma_semana(sesion, datos):
    df = construir_features(sesion)
    fila = _fila(df, datos.producto_a, 3)
    assert fila["target"] == pytest.approx(30.0)


def test_lag_1_es_la_semana_anterior_del_mismo_producto(sesion, datos):
    df = construir_features(sesion)

    fila = _fila(df, datos.producto_a, 2)
    assert fila["lag_1"] == pytest.approx(10.0)  # semana 1 de A

    fila = _fila(df, datos.producto_b, 2)
    assert fila["lag_1"] == pytest.approx(100.0)  # semana 1 de B, no de A


def test_primera_semana_de_un_producto_no_tiene_lag(sesion, datos):
    df = construir_features(sesion)
    fila = _fila(df, datos.producto_a, 1)
    assert pd.isna(fila["lag_1"])


def test_lags_nunca_ven_la_demanda_de_otro_producto(sesion, datos):
    # Ningún valor de features de A puede coincidir con un valor de B: los
    # órdenes de magnitud (decenas vs. cientos) hacen que una fuga sea
    # imposible de no detectar.
    df = construir_features(sesion)
    filas_a = df[df["producto_id"] == datos.producto_a]

    valores_prohibidos = set(VALORES_B)
    for columna in (
        "lag_1", "lag_2", "lag_4", "media_movil_4", "semanas_desde_ultima_venta",
    ):
        valores_presentes = set(filas_a[columna].dropna().tolist())
        assert valores_presentes.isdisjoint(valores_prohibidos), (
            f"'{columna}' del producto A contiene un valor del producto B"
        )


def test_semanas_desde_ultima_venta_no_mezcla_productos(sesion, datos):
    # El producto C tiene rachas de cero; A y B nunca tienen cero. Si la
    # racha de C se filtrara hacia A o B (o viceversa), alguna fila de A/B
    # tendría un valor de racha positivo cuando en realidad nunca hay huecos
    # en su propia serie.
    df = construir_features(sesion)
    for producto_id in (datos.producto_a, datos.producto_b):
        filas = df[df["producto_id"] == producto_id]
        no_primeras = filas[filas["semana_iso"] > 1]
        assert (no_primeras["semanas_desde_ultima_venta"] == 0).all()


def test_media_movil_4_no_incluye_la_semana_actual(sesion, datos):
    df = construir_features(sesion)
    fila = _fila(df, datos.producto_a, 5)
    # media de las semanas 1-4 (10,20,30,40), SIN la semana 5 (50):
    assert fila["media_movil_4"] == pytest.approx((10 + 20 + 30 + 40) / 4)


def test_familia_id_viene_del_producto(sesion, datos):
    df = construir_features(sesion)
    fam_a = sesion.get(Producto, datos.producto_a).familia_id
    fila = _fila(df, datos.producto_a, 3)
    assert fila["familia_id"] == fam_a


def test_especie_id_viene_del_producto(sesion, datos):
    df = construir_features(sesion)
    fila = _fila(df, datos.producto_a, 3)
    assert fila["especie_id"] == datos.especie


def test_trimestre_se_calcula_desde_el_mes(sesion, datos):
    df = construir_features(sesion)
    fila = _fila(df, datos.producto_a, 3)
    assert fila["trimestre"] == (fila["mes"] - 1) // 3 + 1
    assert 1 <= fila["trimestre"] <= 4


def test_semanas_desde_ultima_venta_cuenta_rachas_de_cero(sesion, datos):
    df = construir_features(sesion)
    for semana, esperado in RACHAS_ESPERADAS_C.items():
        fila = _fila(df, datos.producto_c, semana)
        if esperado is None:
            assert pd.isna(fila["semanas_desde_ultima_venta"])
        else:
            assert fila["semanas_desde_ultima_venta"] == pytest.approx(esperado)


def test_persiste_en_features_demanda(sesion, datos):
    construir_features(sesion)
    filas = sesion.query(FeatureDemanda).filter_by(producto_id=datos.producto_a).all()
    assert len(filas) == len(VALORES_A)


# ═══════════════════════ construir_features_horizonte ═══════════════════════

def test_horizonte_continua_justo_despues_de_la_ultima_semana_real(sesion, datos):
    horizonte = construir_features_horizonte(sesion, semanas=4)
    semanas_a = sorted(
        horizonte[horizonte["producto_id"] == datos.producto_a]["semana_iso"].tolist()
    )
    assert semanas_a == [6, 7, 8, 9]  # A tiene datos hasta la semana 5


def test_horizonte_usa_el_ultimo_valor_real_como_lag_1(sesion, datos):
    horizonte = construir_features_horizonte(sesion, semanas=4)
    fila = _fila(horizonte, datos.producto_a, 6)
    assert fila["lag_1"] == pytest.approx(50.0)  # última semana real de A


def test_horizonte_no_tiene_columna_target(sesion, datos):
    horizonte = construir_features_horizonte(sesion, semanas=4)
    assert "target" not in horizonte.columns
    assert list(horizonte.columns) == ["producto_id", "anio", "semana_iso", *FEATURES]


def test_horizonte_trae_especie_id_y_trimestre(sesion, datos):
    horizonte = construir_features_horizonte(sesion, semanas=2)
    fila = _fila(horizonte, datos.producto_a, 6)
    assert fila["especie_id"] == datos.especie
    assert 1 <= fila["trimestre"] <= 4


def test_horizonte_semanas_desde_ultima_venta_crece_sin_datos_nuevos(sesion, datos):
    # C: última semana real (6) tuvo venta (20) -> la semana 7 del horizonte
    # arranca en 0 rachas, y cada semana siguiente sin dato nuevo suma 1,
    # porque el horizonte nunca "inventa" una venta que no se observó.
    horizonte = construir_features_horizonte(sesion, semanas=3)
    valores = [
        _fila(horizonte, datos.producto_c, semana)["semanas_desde_ultima_venta"]
        for semana in (7, 8, 9)
    ]
    assert valores == [0.0, 1.0, 2.0]
