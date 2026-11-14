"""Métricas de evaluación del pronóstico de demanda.  RF08."""
from __future__ import annotations

import numpy as np


def mase(y_true: np.ndarray, y_pred: np.ndarray, y_naive: np.ndarray) -> float:
    """MASE = MAE(modelo) / MAE(naive)."""
    y_true = np.asarray(y_true, dtype=float)
    y_pred = np.asarray(y_pred, dtype=float)
    y_naive = np.asarray(y_naive, dtype=float)

    mae_modelo = float(np.mean(np.abs(y_true - y_pred)))
    mae_naive = float(np.mean(np.abs(y_true - y_naive)))

    if mae_naive == 0:
        return float("inf")
    return mae_modelo / mae_naive


def calcular_metricas(y_true: np.ndarray, y_pred: np.ndarray, y_naive: np.ndarray) -> dict:
    """MAE, RMSE, R² y MASE. Sin MAPE — ver el docstring del módulo."""
    y_true = np.asarray(y_true, dtype=float)
    y_pred = np.asarray(y_pred, dtype=float)

    error = y_true - y_pred
    mae = float(np.mean(np.abs(error)))
    rmse = float(np.sqrt(np.mean(error**2)))

    varianza_total = float(np.sum((y_true - y_true.mean()) ** 2))
    r2 = float(1 - np.sum(error**2) / varianza_total) if varianza_total > 0 else float("nan")

    return {
        "mae": mae,
        "rmse": rmse,
        "r2": r2,
        "mase": mase(y_true, y_pred, y_naive),
    }
