"""Pruebas de app/ml/evaluate.py — RF08.

Valor conocido, calculado a mano:

  y_true  = [10, 20, 30, 40]
  y_pred  = [10, 22, 28, 44]  -> errores [0, 2, 2, 4]  -> MAE modelo = 8/4 = 2
  y_naive = [ 8, 16, 24, 32]  -> errores [2, 4, 6, 8]   -> MAE naive  = 20/4 = 5

  MASE = 2 / 5 = 0.4 exacto (el modelo le gana claramente al ingenuo).
  RMSE = sqrt((0+4+4+16)/4) = sqrt(6)
  R²   = 1 - Σerror² / Σ(y_true - media)²
       = 1 - 24/500 = 0.952 exacto (media=25; desvíos -15,-5,5,15 -> 500)
"""
import math

import numpy as np
import pytest

from app.ml.evaluate import calcular_metricas, mase

Y_TRUE = [10, 20, 30, 40]
Y_PRED = [10, 22, 28, 44]
Y_NAIVE = [8, 16, 24, 32]


def test_mase_valor_conocido():
    assert mase(Y_TRUE, Y_PRED, Y_NAIVE) == pytest.approx(0.4)


def test_mase_modelo_identico_al_naive_es_uno():
    assert mase(Y_TRUE, Y_NAIVE, Y_NAIVE) == pytest.approx(1.0)


def test_mase_naive_perfecto_es_infinito():
    # El baseline ingenuo acierta exacto (MAE naive = 0): no hay con qué
    # normalizar, así que se devuelve infinito en vez de dividir entre cero.
    y_true = [10, 10, 10]
    y_naive = [10, 10, 10]
    y_pred = [11, 9, 10]
    assert mase(y_true, y_pred, y_naive) == float("inf")


def test_calcular_metricas_valores_conocidos():
    resultado = calcular_metricas(Y_TRUE, Y_PRED, Y_NAIVE)

    assert resultado["mae"] == pytest.approx(2.0)
    assert resultado["rmse"] == pytest.approx(math.sqrt(6))
    assert resultado["r2"] == pytest.approx(0.952)
    assert resultado["mase"] == pytest.approx(0.4)


def test_calcular_metricas_sin_mape():
    resultado = calcular_metricas(Y_TRUE, Y_PRED, Y_NAIVE)
    assert "mape" not in resultado


def test_calcular_metricas_target_constante_r2_es_nan():
    # Sin variación en y_true no hay nada que el modelo pueda "explicar":
    # R² no está definido, y se devuelve NaN en vez de un número engañoso.
    y_true = [10, 10, 10]
    resultado = calcular_metricas(y_true, [11, 9, 10], [10, 10, 10])
    assert np.isnan(resultado["r2"])
