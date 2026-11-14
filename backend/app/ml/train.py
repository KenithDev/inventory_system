"""Entrenamiento y selección del modelo de pronóstico de demanda.  RF08.

Compite solo los dos algoritmos de la tesis: LightGBM y XGBoost. El pronóstico
ingenuo (repetir la última semana) no es candidato: es la vara contra la que
se mide el MASE de ambos. El orquestador está en `app/ml/pipeline/`; aquí
viven las piezas que sus nodos llaman.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

import joblib
import lightgbm as lgb
import numpy as np
import pandas as pd
import xgboost as xgb
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.ml.evaluate import calcular_metricas, mase
from app.ml.features import FEATURES
from app.models import ModeloML

logger = logging.getLogger(__name__)

ALGORITMOS = ("lightgbm", "xgboost")
NUM_BOOST_ROUND = 200

# Tweedie: la demanda semanal es intermitente (≈75 % de semanas-producto sin
# venta) y con picos. Con error cuadrático los modelos sobrestimaban el doble;
# con L1 "ganaban" el MASE prediciendo casi siempre cero (sesgo 0.10), lo que
# deja el punto de reorden en nada. Tweedie modela justamente ceros + montos
# positivos sesgados, y es el estándar para este tipo de demanda.
PARAMETROS_LIGHTGBM = {
    "objective": "tweedie",
    "tweedie_variance_power": 1.3,
    "metric": "mae",
    "verbosity": -1,
    "deterministic": True,
    "num_leaves": 7,
    "min_data_in_leaf": 10,
    "learning_rate": 0.03,
}

PARAMETROS_XGBOOST = {
    "objective": "reg:tweedie",
    "tweedie_variance_power": 1.3,
    "eval_metric": "mae",
    "max_depth": 3,
    "min_child_weight": 10,
    "eta": 0.03,
}

#: Sesgo = demanda predicha total ÷ demanda real total en el walk-forward.
#: Fuera de este rango un modelo puede tener buen MASE y aun así sugerir
#: producir muy poco (o demasiado). `None` desactiva el filtro.
RANGO_SESGO: tuple[float, float] | None = (0.8, 1.25)


@dataclass
class ModeloLightGBM:
    booster: lgb.Booster

    def predict(self, X: pd.DataFrame) -> np.ndarray:
        return np.asarray(self.booster.predict(X[FEATURES]))


@dataclass
class ModeloXGBoost:
    booster: xgb.Booster

    def predict(self, X: pd.DataFrame) -> np.ndarray:
        return np.asarray(self.booster.predict(xgb.DMatrix(X[FEATURES])))


def walk_forward_splits(
    df: pd.DataFrame, n_splits: int = 4
) -> list[tuple[pd.DataFrame, pd.DataFrame]]:
    """Particiones donde cada `train_fold` es estrictamente anterior a su `test_fold`."""
    periodos = sorted(
        {(int(a), int(s)) for a, s in zip(df["anio"], df["semana_iso"], strict=True)}
    )
    if len(periodos) < n_splits + 1:
        raise ValueError(
            f"Se necesitan al menos {n_splits + 1} semanas distintas para "
            f"{n_splits} particiones walk-forward; hay {len(periodos)}."
        )

    bloques = [list(b) for b in np.array_split(periodos, n_splits + 1)]
    columna_periodo = list(zip(df["anio"].astype(int), df["semana_iso"].astype(int), strict=True))

    splits = []
    for i in range(1, n_splits + 1):
        periodos_train = {tuple(int(x) for x in p) for bloque in bloques[:i] for p in bloque}
        periodos_test = {tuple(int(x) for x in p) for p in bloques[i]}
        en_train = [p in periodos_train for p in columna_periodo]
        en_test = [p in periodos_test for p in columna_periodo]
        splits.append((df[en_train].reset_index(drop=True), df[en_test].reset_index(drop=True)))
    return splits


def entrenar_lightgbm(X_train: pd.DataFrame, y_train: pd.Series, seed: int = 42) -> lgb.Booster:
    """LightGBM global. `familia_id`/`especie_id` entran como features categóricas."""
    conjunto = lgb.Dataset(
        X_train[FEATURES], label=y_train,
        categorical_feature=["familia_id", "especie_id"], free_raw_data=False,
    )
    parametros = {**PARAMETROS_LIGHTGBM, "seed": seed}
    return lgb.train(parametros, conjunto, num_boost_round=NUM_BOOST_ROUND)


def entrenar_xgboost(X_train: pd.DataFrame, y_train: pd.Series, seed: int = 42) -> xgb.Booster:
    """XGBoost global, mismos hiperparámetros conservadores que LightGBM."""
    dtrain = xgb.DMatrix(X_train[FEATURES], label=y_train)
    parametros = {**PARAMETROS_XGBOOST, "seed": seed}
    return xgb.train(parametros, dtrain, num_boost_round=NUM_BOOST_ROUND)


ENTRENADORES = {
    "lightgbm": (entrenar_lightgbm, ModeloLightGBM, PARAMETROS_LIGHTGBM),
    "xgboost": (entrenar_xgboost, ModeloXGBoost, PARAMETROS_XGBOOST),
}


def predecir_naive(serie_historica: pd.Series) -> np.ndarray:
    """Referencia del MASE: repite el último valor observado."""
    valores = np.asarray(serie_historica, dtype=float)
    valores = valores[~np.isnan(valores)]
    if valores.size == 0:
        return np.array([0.0])
    return np.array([valores[-1]])


def _series_por_producto(df: pd.DataFrame) -> dict[int, pd.Series]:
    ordenado = df.sort_values(["anio", "semana_iso"])
    return {
        int(pid): grupo["target"].reset_index(drop=True)
        for pid, grupo in ordenado.groupby("producto_id")
    }


def prediccion_naive_fold(train_fold: pd.DataFrame, test_fold: pd.DataFrame) -> np.ndarray:
    historia = _series_por_producto(train_fold)
    vacia = pd.Series(dtype=float)
    return np.array(
        [predecir_naive(historia.get(int(pid), vacia))[0] for pid in test_fold["producto_id"]]
    )


def evaluar_algoritmo(
    algoritmo: str, splits: list[tuple[pd.DataFrame, pd.DataFrame]], seed: int = 42
) -> dict:
    """Walk-forward de un algoritmo: métricas por fold y agregadas.

    MAE, RMSE y R² se promedian entre folds. El MASE se calcula sobre todos los
    folds juntos (MAE total del modelo ÷ MAE total del ingenuo): un fold en el
    que el ingenuo acierta de casualidad ya no vuelve infinito el promedio.
    """
    entrenar, envoltorio, _ = ENTRENADORES[algoritmo]
    por_fold, reales, predichos, ingenuos = [], [], [], []

    for train_fold, test_fold in splits:
        if train_fold.empty or test_fold.empty:
            continue
        modelo = envoltorio(booster=entrenar(train_fold, train_fold["target"], seed=seed))
        y_pred = np.clip(modelo.predict(test_fold), 0, None)
        y_naive = prediccion_naive_fold(train_fold, test_fold)
        y_true = test_fold["target"].to_numpy(dtype=float)

        por_fold.append(calcular_metricas(y_true, y_pred, y_naive))
        reales.append(y_true)
        predichos.append(y_pred)
        ingenuos.append(y_naive)

    if not por_fold:
        return {}

    agregadas = {
        clave: float(np.nanmean([m[clave] for m in por_fold])) for clave in ("mae", "rmse", "r2")
    }
    y_true, y_pred = np.concatenate(reales), np.concatenate(predichos)
    agregadas["mase"] = mase(y_true, y_pred, np.concatenate(ingenuos))
    agregadas["sesgo"] = float(y_pred.sum() / y_true.sum()) if y_true.sum() > 0 else float("nan")
    return {"metricas": agregadas, "por_fold": por_fold}


def _sesgo_aceptable(metricas: dict[str, float]) -> bool:
    sesgo = metricas.get("sesgo")
    if RANGO_SESGO is None or sesgo is None or not np.isfinite(sesgo):
        return True
    return RANGO_SESGO[0] <= sesgo <= RANGO_SESGO[1]


def seleccionar_ganador(metricas: dict[str, dict[str, float]]) -> str:
    """Menor MASE entre los de sesgo aceptable; a igualdad, menor MAE.

    Si ningún algoritmo cae dentro de `RANGO_SESGO`, decide el MASE solo.
    """
    candidatos = {a: m for a, m in metricas.items() if _sesgo_aceptable(m)} or metricas
    return min(candidatos, key=lambda a: (candidatos[a]["mase"], candidatos[a]["mae"]))


def entrenar_final(algoritmo: str, df: pd.DataFrame, seed: int = 42) -> tuple[object, dict]:
    """Reentrena el ganador con TODO el histórico disponible."""
    entrenar, envoltorio, parametros = ENTRENADORES[algoritmo]
    modelo = envoltorio(booster=entrenar(df, df["target"], seed=seed))
    return modelo, {**parametros, "seed": seed, "num_boost_round": NUM_BOOST_ROUND}


def _version_siguiente(db: Session) -> int:
    actual = db.scalar(select(func.max(ModeloML.version)))
    return (actual or 0) + 1


def _finito(valor: float) -> float | None:
    return valor if np.isfinite(valor) else None


def guardar_modelo(
    db: Session,
    *,
    modelo_final: object,
    hiperparametros: dict,
    ganador: str,
    metricas: dict[str, dict[str, float]],
    ruta_artifacts: str,
    entrenable: pd.DataFrame,
) -> ModeloML:
    """Serializa el artefacto y lo registra como el ÚNICO modelo activo.

    La comparación completa entre algoritmos queda en `hiperparametros` para
    poder mostrarla sin reentrenar.
    """
    Path(ruta_artifacts).mkdir(parents=True, exist_ok=True)
    version = _version_siguiente(db)
    ruta = Path(ruta_artifacts) / f"modelo_v{version}.pkl"
    joblib.dump(modelo_final, ruta)

    db.execute(update(ModeloML).where(ModeloML.activo.is_(True)).values(activo=False))

    comparacion = {
        algoritmo: {clave: _finito(valor) for clave, valor in valores.items()}
        for algoritmo, valores in metricas.items()
    }
    m = metricas[ganador]
    fila = ModeloML(
        nombre=f"pronostico_demanda_v{version}",
        algoritmo=ganador,
        version=version,
        ruta_artefacto=str(ruta),
        mae=m["mae"],
        rmse=m["rmse"],
        r2=_finito(m["r2"]),
        mase=_finito(m["mase"]),
        hiperparametros={**hiperparametros, "comparacion": comparacion},
        semanas_entrenamiento=int(entrenable[["anio", "semana_iso"]].drop_duplicates().shape[0]),
        activo=True,
    )
    db.add(fila)
    db.flush()
    return fila


def ejecutar(db: Session, ruta_artifacts: str = "app/ml/artifacts", n_splits: int = 4) -> dict:
    """Corre el pipeline de entrenamiento y devuelve las métricas por algoritmo.

    `{}` si no hubo datos suficientes. No registra la ejecución en
    `ejecuciones_ml`: eso lo hace `app.ml.pipeline.ejecutar_entrenamiento`.
    """
    from app.ml.pipeline import pipeline_entrenamiento

    contexto = pipeline_entrenamiento().correr(
        db, ruta_artifacts=ruta_artifacts, n_splits=n_splits
    )
    return contexto.datos.get("metricas", {}) if contexto.exito else {}
