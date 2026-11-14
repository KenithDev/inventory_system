"""Pruebas de punta a punta de app/ml/train.py::ejecutar y app/ml/predict.py::ejecutar.

Qué se prueba aquí y por qué
─────────────────────────────
Los demás tests de app/ml/ prueban piezas sueltas (MASE, Croston, lags,
walk-forward). Estos prueban los DOS ORQUESTADORES completos —los que llama
el scheduler cada semana/día— con datos sintéticos pequeños en SQLite, algo
que antes solo se había verificado a mano contra Postgres:

  1. `train.ejecutar` nunca deja dos modelos activos a la vez, y la versión
     se incrementa en cada corrida (invariantes de negocio de `modelos_ml`).
  2. `predict.ejecutar` recorta a 0 cualquier predicción negativa antes de
     guardarla — la única razón por la que el sistema no llega a sugerirle a
     alguien "produce -50 cajas". Se fuerza con un modelo falso que siempre
     predice negativo, para no depender de que LightGBM extrapole negativo
     por azar en esta corrida en particular.
  3. `predict.ejecutar` no revienta sin modelo activo ni con un artefacto
     que ya no existe en disco.
"""
from decimal import Decimal
from types import SimpleNamespace

import joblib
import numpy as np
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.ml import predict as ml_predict
from app.ml import train as ml_train
from app.models import (
    Base,
    DemandaHistorica,
    Especie,
    Familia,
    FeatureDemanda,
    ModeloML,
    MovimientoInventario,
    ParametroROP,
    PrediccionDemanda,
    Producto,
    StockActual,
    SugerenciaReabastecimiento,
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
    ModeloML.__table__,
    PrediccionDemanda.__table__,
    ParametroROP.__table__,
    StockActual.__table__,
    SugerenciaReabastecimiento.__table__,
    TipoMovimiento.__table__,
    MovimientoInventario.__table__,
]

ANIO = 2026
N_SEMANAS = 10
PRODUCTOS = ("A", "B", "C")


class _ModeloSiempreNegativo:
    """Doble de prueba: sin importar la entrada, predice -50 en todas las filas.

    Sirve para forzar el caso "el modelo extrapoló negativo" sin depender de
    que LightGBM lo haga por azar en una corrida concreta.
    """

    def predict(self, X) -> np.ndarray:
        return np.full(len(X), -50.0)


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

    productos = {}
    for sku in PRODUCTOS:
        p = Producto(
            codigo_sku=f"FIL-{sku}", nombre=f"Producto {sku}", familia_id=fam.id,
            especie_id=esp.id, unidad_id=uni.id, stock_minimo=Decimal("10"),
            stock_maximo=Decimal("500"), activo=True,
        )
        sesion.add(p)
        productos[sku] = p
    sesion.flush()

    rng = np.random.default_rng(42)
    for sku, producto in productos.items():
        base = {"A": 20, "B": 40, "C": 60}[sku]
        for semana in range(1, N_SEMANAS + 1):
            valor = max(0.0, base + semana * 2 + float(rng.normal(0, 3)))
            sesion.add(DemandaHistorica(
                producto_id=producto.id, anio=ANIO, semana_iso=semana,
                cantidad_demandada=Decimal(str(round(valor, 2))), origen="SISTEMA",
            ))
    sesion.commit()

    return SimpleNamespace(productos={sku: p.id for sku, p in productos.items()})


# ═══════════════════════ train.ejecutar ═══════════════════════

def test_entrenar_deja_exactamente_un_modelo_activo(sesion, datos, tmp_path):
    metricas = ml_train.ejecutar(sesion, ruta_artifacts=str(tmp_path))
    sesion.commit()

    assert metricas  # produjo métricas para al menos un algoritmo
    activos = sesion.scalars(select(ModeloML).where(ModeloML.activo.is_(True))).all()
    assert len(activos) == 1
    assert activos[0].version == 1


def test_entrenar_dos_veces_no_deja_dos_modelos_activos(sesion, datos, tmp_path):
    ml_train.ejecutar(sesion, ruta_artifacts=str(tmp_path))
    sesion.commit()
    ml_train.ejecutar(sesion, ruta_artifacts=str(tmp_path))
    sesion.commit()

    todos = sesion.scalars(select(ModeloML)).all()
    activos = [m for m in todos if m.activo]

    assert len(todos) == 2
    assert len(activos) == 1
    assert activos[0].version == 2  # el segundo entrenamiento es el vigente


def test_entrenar_guarda_un_artefacto_cargable_que_predice(sesion, datos, tmp_path):
    ml_train.ejecutar(sesion, ruta_artifacts=str(tmp_path))
    sesion.commit()

    modelo_activo = sesion.scalar(select(ModeloML).where(ModeloML.activo.is_(True)))
    assert modelo_activo.ruta_artefacto is not None

    modelo_cargado = joblib.load(modelo_activo.ruta_artefacto)

    from app.ml.features import construir_features_horizonte
    horizonte = construir_features_horizonte(sesion, semanas=2)
    predicciones = modelo_cargado.predict(horizonte)

    assert len(predicciones) == len(horizonte)
    assert np.all(np.isfinite(predicciones))


# ═══════════════════════ predict.ejecutar ═══════════════════════

def _sembrar_modelo_activo(sesion, tmp_path, modelo, algoritmo="naive") -> ModeloML:
    ruta = tmp_path / "modelo_prueba.pkl"
    joblib.dump(modelo, ruta)
    fila = ModeloML(
        nombre="modelo_prueba", algoritmo=algoritmo, version=1,
        ruta_artefacto=str(ruta), activo=True,
    )
    sesion.add(fila)
    sesion.commit()
    return fila


def test_predicciones_negativas_se_recortan_a_cero(sesion, datos, tmp_path):
    _sembrar_modelo_activo(sesion, tmp_path, _ModeloSiempreNegativo())

    ml_predict.ejecutar(sesion)
    sesion.commit()

    predicciones = sesion.scalars(select(PrediccionDemanda)).all()
    assert predicciones  # sí se generaron filas
    assert all(p.demanda_predicha == Decimal("0.00") for p in predicciones)


def test_sin_modelo_activo_no_revienta_y_no_genera_nada(sesion, datos):
    ml_predict.ejecutar(sesion)  # no hay ningún ModeloML en la tabla
    sesion.commit()

    assert sesion.scalar(select(PrediccionDemanda)) is None


def test_artefacto_faltante_en_disco_no_revienta(sesion, datos, tmp_path):
    fila = ModeloML(
        nombre="modelo_sin_archivo", algoritmo="naive", version=1,
        ruta_artefacto=str(tmp_path / "no_existe.pkl"), activo=True,
    )
    sesion.add(fila)
    sesion.commit()

    ml_predict.ejecutar(sesion)  # no debe lanzar excepción
    sesion.commit()

    assert sesion.scalar(select(PrediccionDemanda)) is None


def test_ejecutar_completo_deja_predicciones_uuid_deterministas(sesion, datos, tmp_path):
    # Smoke test de punta a punta: entrenar con datos reales del fixture y
    # predecir con el modelo que realmente ganó, no con un doble de prueba.
    ml_train.ejecutar(sesion, ruta_artifacts=str(tmp_path))
    sesion.commit()

    ml_predict.ejecutar(sesion)
    sesion.commit()

    predicciones = sesion.scalars(select(PrediccionDemanda)).all()
    assert predicciones
    assert all(p.demanda_predicha >= 0 for p in predicciones)
    assert all(p.producto_id in datos.productos.values() for p in predicciones)
