"""Pipeline de entrenamiento semanal — LightGBM vs XGBoost.  RF08.

    extraer_ventas → construir_features → validar_datos → particionar_walk_forward
        particionar_walk_forward ─┬─ entrenar_lightgbm ─┬─ seleccionar_modelo → registrar_modelo
                                  └─ entrenar_xgboost  ─┘
"""
from __future__ import annotations

import math

from app.ml import etl, features, train
from app.ml.pipeline.nucleo import Contexto, Nodo, Pipeline, PipelineOmitido


def _extraer_ventas(ctx: Contexto) -> dict:
    demanda = etl.construir_demanda_historica(ctx.db)
    return {
        "filas": int(len(demanda)),
        "productos": int(demanda["producto_id"].nunique()) if not demanda.empty else 0,
    }


def _construir_features(ctx: Contexto) -> dict:
    df = features.construir_features(ctx.db)
    ctx.datos["features"] = df
    return {"filas": int(len(df)), "features": len(features.FEATURES)}


def _validar_datos(ctx: Contexto) -> dict:
    df = ctx.datos["features"]
    entrenable = df.dropna(subset=["target", "producto_id", "familia_id"])
    if entrenable.empty:
        raise PipelineOmitido("No hay demanda histórica con producto y familia para entrenar.")

    semanas = int(entrenable[["anio", "semana_iso"]].drop_duplicates().shape[0])
    minimo = ctx.parametros["n_splits"] + 1
    if semanas < minimo:
        raise PipelineOmitido(
            f"Hay {semanas} semanas de historia; el walk-forward necesita al menos {minimo}."
        )

    ctx.datos["entrenable"] = entrenable
    return {
        "filas": int(len(entrenable)),
        "productos": int(entrenable["producto_id"].nunique()),
        "semanas": semanas,
        # Qué tan intermitente es la demanda: semanas-producto sin ninguna venta.
        "proporcion_ceros": round(float((entrenable["target"] == 0).mean()), 4),
    }


def _particionar(ctx: Contexto) -> dict:
    splits = train.walk_forward_splits(ctx.datos["entrenable"], n_splits=ctx.parametros["n_splits"])
    ctx.datos["splits"] = splits
    return {
        "folds": len(splits),
        "filas_test": [int(len(test)) for _, test in splits],
    }


def _redondeo(valor: float) -> float | None:
    return round(valor, 4) if math.isfinite(valor) else None


def _entrenador(algoritmo: str):
    def _entrenar(ctx: Contexto) -> dict:
        evaluacion = train.evaluar_algoritmo(algoritmo, ctx.datos["splits"])
        if not evaluacion:
            raise PipelineOmitido(f"Ningún fold produjo métricas para {algoritmo}.")
        ctx.datos.setdefault("metricas", {})[algoritmo] = evaluacion["metricas"]
        return {
            **{clave: _redondeo(valor) for clave, valor in evaluacion["metricas"].items()},
            "folds": len(evaluacion["por_fold"]),
        }
    return _entrenar


def _seleccionar(ctx: Contexto) -> dict:
    ganador = train.seleccionar_ganador(ctx.datos["metricas"])
    ctx.datos["ganador"] = ganador
    return {
        "ganador": ganador,
        "criterio": "menor MASE con sesgo dentro de "
        f"{train.RANGO_SESGO} (desempate: MAE)" if train.RANGO_SESGO else "menor MASE",
    }


def _registrar(ctx: Contexto) -> dict:
    ganador = ctx.datos["ganador"]
    modelo_final, hiperparametros = train.entrenar_final(ganador, ctx.datos["entrenable"])
    fila = train.guardar_modelo(
        ctx.db,
        modelo_final=modelo_final,
        hiperparametros=hiperparametros,
        ganador=ganador,
        metricas=ctx.datos["metricas"],
        ruta_artifacts=ctx.parametros["ruta_artifacts"],
        entrenable=ctx.datos["entrenable"],
    )
    ctx.datos["modelo_fila"] = fila
    return {"modelo_id": fila.id, "version": fila.version, "algoritmo": fila.algoritmo}


def pipeline_entrenamiento() -> Pipeline:
    return Pipeline("ENTRENAMIENTO", [
        Nodo("extraer_ventas", "Agrega las ventas del kardex por producto y semana ISO",
             _extraer_ventas),
        Nodo("construir_features", "Lags, medias móviles, calendario y catálogo",
             _construir_features, ("extraer_ventas",)),
        Nodo("validar_datos", "Comprueba que haya historia suficiente para entrenar",
             _validar_datos, ("construir_features",)),
        Nodo("particionar_walk_forward", "Folds temporales: entrenar siempre con el pasado",
             _particionar, ("validar_datos",)),
        Nodo("entrenar_lightgbm", "Entrena y evalúa LightGBM en cada fold",
             _entrenador("lightgbm"), ("particionar_walk_forward",)),
        Nodo("entrenar_xgboost", "Entrena y evalúa XGBoost en cada fold",
             _entrenador("xgboost"), ("particionar_walk_forward",)),
        Nodo("seleccionar_modelo", "Elige el algoritmo con menor MASE",
             _seleccionar, ("entrenar_lightgbm", "entrenar_xgboost")),
        Nodo("registrar_modelo", "Reentrena el ganador con toda la historia y lo activa",
             _registrar, ("seleccionar_modelo",)),
    ])
