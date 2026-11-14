"""Pruebas de app/ml/train.py — RF08.

Dos partes:

1. `walk_forward_splits` — cubre la regla no negociable del walk-forward:
   cada `train_fold` debe ser estrictamente anterior a su `test_fold`
   correspondiente, nunca al revés. Un dataset sintético de 3 productos x 12
   semanas (2026-W01..W12) alcanza para 4 particiones (n_splits=4 necesita al
   menos 5 semanas distintas).

2. La competencia entre los dos algoritmos de la tesis (LightGBM y XGBoost):
   el ingenuo solo es la referencia del MASE, nunca un candidato, y el
   ganador es el de menor MASE.
"""
import numpy as np
import pandas as pd
import pytest
import xgboost as xgb

from app.ml.train import (
    ALGORITMOS,
    FEATURES,
    entrenar_xgboost,
    evaluar_algoritmo,
    predecir_naive,
    seleccionar_ganador,
    walk_forward_splits,
)


def _dataset(n_semanas: int = 12, productos=(1, 2, 3)) -> pd.DataFrame:
    filas = [
        {"producto_id": producto_id, "anio": 2026, "semana_iso": semana, "target": semana * 10}
        for producto_id in productos
        for semana in range(1, n_semanas + 1)
    ]
    return pd.DataFrame(filas)


def _periodo_maximo(df: pd.DataFrame) -> tuple[int, int]:
    fila = df.sort_values(["anio", "semana_iso"]).iloc[-1]
    return int(fila["anio"]), int(fila["semana_iso"])


def _periodo_minimo(df: pd.DataFrame) -> tuple[int, int]:
    fila = df.sort_values(["anio", "semana_iso"]).iloc[0]
    return int(fila["anio"]), int(fila["semana_iso"])


def test_cada_train_fold_es_anterior_a_su_test_fold():
    df = _dataset()
    splits = walk_forward_splits(df, n_splits=4)

    assert len(splits) == 4
    for train_fold, test_fold in splits:
        assert not train_fold.empty
        assert not test_fold.empty
        assert _periodo_maximo(train_fold) < _periodo_minimo(test_fold)


def test_los_folds_crecen_de_forma_acumulada():
    # Cada train_fold del split i+1 contiene todo el train_fold (y test_fold)
    # del split i: walk-forward es expansivo, no una ventana que se descarta.
    df = _dataset()
    splits = walk_forward_splits(df, n_splits=4)

    for anterior, siguiente in zip(splits, splits[1:], strict=False):
        train_anterior, test_anterior = anterior
        train_siguiente, _ = siguiente
        assert len(train_siguiente) >= len(train_anterior) + len(test_anterior)


def test_nunca_mezcla_semanas_de_distintos_productos_fuera_de_orden():
    # Aunque el dataset tenga varios productos por semana, ningún periodo del
    # test_fold puede aparecer también en el train_fold.
    df = _dataset()
    splits = walk_forward_splits(df, n_splits=4)

    for train_fold, test_fold in splits:
        periodos_train = set(zip(train_fold["anio"], train_fold["semana_iso"], strict=True))
        periodos_test = set(zip(test_fold["anio"], test_fold["semana_iso"], strict=True))
        assert periodos_train.isdisjoint(periodos_test)


def test_sin_semanas_suficientes_lanza_value_error():
    df = _dataset(n_semanas=3)  # n_splits=4 exige al menos 5 semanas distintas
    with pytest.raises(ValueError):
        walk_forward_splits(df, n_splits=4)


# ═══════════════════════ predecir_naive (referencia del MASE) ═══════════════════════

def test_naive_repite_el_ultimo_valor():
    serie = pd.Series([10, 20, 30, 40, 5])
    assert predecir_naive(serie) == pytest.approx([5.0])


def test_naive_serie_vacia_es_cero():
    assert predecir_naive(pd.Series(dtype=float)) == pytest.approx([0.0])


# ═══════════════════════ competencia LightGBM vs XGBoost ═══════════════════════

def test_solo_compiten_los_dos_algoritmos_de_la_tesis():
    assert ALGORITMOS == ("lightgbm", "xgboost")


def test_gana_el_menor_mase():
    metricas = {
        "lightgbm": {"mae": 10.0, "mase": 0.8},
        "xgboost": {"mae": 9.0, "mase": 0.9},
    }
    assert seleccionar_ganador(metricas) == "lightgbm"


def test_a_igual_mase_desempata_el_mae():
    metricas = {
        "lightgbm": {"mae": 10.0, "mase": 0.9},
        "xgboost": {"mae": 9.0, "mase": 0.9},
    }
    assert seleccionar_ganador(metricas) == "xgboost"


@pytest.mark.parametrize("algoritmo", ALGORITMOS)
def test_evaluar_algoritmo_da_metricas_por_fold_y_agregadas(algoritmo):
    rng = np.random.default_rng(7)
    filas = []
    for producto_id in (1, 2, 3):
        for semana in range(1, 21):
            filas.append({
                "producto_id": producto_id, "anio": 2026, "semana_iso": semana,
                **{f: float(rng.uniform(0, 30)) for f in FEATURES},
                "target": float(rng.uniform(0, 30)),
            })
    df = pd.DataFrame(filas)

    resultado = evaluar_algoritmo(algoritmo, walk_forward_splits(df, n_splits=4))

    assert len(resultado["por_fold"]) == 4
    assert set(resultado["metricas"]) == {"mae", "rmse", "r2", "mase", "sesgo"}
    assert np.isfinite(resultado["metricas"]["mase"])


# ═══════════════════════ entrenar_xgboost ═══════════════════════

def test_xgboost_entrena_y_predice_valores_finitos():
    # Smoke test: no hay un valor "conocido" para el pronóstico de un árbol
    # de gradient boosting — lo que se puede verificar es que corre, que
    # predice para cada fila, y que nunca devuelve NaN/inf.
    rng = np.random.default_rng(42)
    n = 60
    X = pd.DataFrame({
        "lag_1": rng.uniform(0, 50, n), "lag_2": rng.uniform(0, 50, n),
        "lag_4": rng.uniform(0, 50, n), "lag_8": rng.uniform(0, 50, n),
        "media_movil_4": rng.uniform(0, 50, n), "media_movil_8": rng.uniform(0, 50, n),
        "semanas_desde_ultima_venta": rng.integers(0, 5, n).astype(float),
        "mes": rng.integers(1, 13, n), "trimestre": rng.integers(1, 5, n),
        "semana_del_anio": rng.integers(1, 53, n), "cantidad_producida": rng.uniform(0, 20, n),
        "familia_id": rng.integers(1, 4, n), "especie_id": rng.integers(1, 4, n),
    })
    assert list(X.columns) == FEATURES
    y = pd.Series(rng.uniform(0, 100, n))

    booster = entrenar_xgboost(X, y, seed=42)
    predicciones = booster.predict(xgb.DMatrix(X[FEATURES]))

    assert len(predicciones) == n
    assert np.all(np.isfinite(predicciones))


def test_un_mase_mejor_con_sesgo_inaceptable_no_gana():
    # Predecir casi siempre cero puede dar buen MASE en demanda intermitente,
    # pero deja el punto de reorden en nada.
    metricas = {
        "lightgbm": {"mae": 10.0, "mase": 0.85, "sesgo": 1.02},
        "xgboost": {"mae": 8.0, "mase": 0.60, "sesgo": 0.40},
    }
    assert seleccionar_ganador(metricas) == "lightgbm"


def test_si_ninguno_tiene_sesgo_aceptable_decide_el_mase():
    metricas = {
        "lightgbm": {"mae": 10.0, "mase": 0.85, "sesgo": 0.5},
        "xgboost": {"mae": 8.0, "mase": 0.60, "sesgo": 0.4},
    }
    assert seleccionar_ganador(metricas) == "xgboost"
