"""Pipeline de predicción diaria — pronóstico, ROP y sugerencias.  RF08 · RF09.

    actualizar_demanda → cargar_modelo → predecir_horizonte → recalcular_rop → generar_sugerencias
"""
from __future__ import annotations

from sqlalchemy import select

from app.ml import etl, predict
from app.ml.features import construir_features_horizonte
from app.ml.pipeline.nucleo import Contexto, Nodo, Pipeline, PipelineOmitido
from app.models import ModeloML, ParametroROP, SugerenciaReabastecimiento


def _actualizar_demanda(ctx: Contexto) -> dict:
    demanda = etl.construir_demanda_historica(ctx.db)
    return {"filas": int(len(demanda))}


def _cargar_modelo(ctx: Contexto) -> dict:
    fila = ctx.db.scalar(select(ModeloML).where(ModeloML.activo.is_(True)))
    if fila is None:
        raise PipelineOmitido("No hay modelo activo: primero hay que entrenar.")
    modelo = predict.cargar_modelo_activo(fila)
    if modelo is None:
        raise PipelineOmitido(f"No se pudo cargar el artefacto '{fila.ruta_artefacto}'.")
    ctx.datos["modelo_fila"], ctx.datos["modelo"] = fila, modelo
    return {"modelo_id": fila.id, "algoritmo": fila.algoritmo, "version": fila.version}


def _predecir_horizonte(ctx: Contexto) -> dict:
    semanas = ctx.parametros.get("semanas", predict.SEMANAS_HORIZONTE)
    X = construir_features_horizonte(ctx.db, semanas=semanas, modelo=ctx.datos["modelo"])
    if X.empty:
        raise PipelineOmitido("demanda_historica no tiene historia suficiente para predecir.")
    valores = predict.predecir(ctx.datos["modelo"], X)
    predict.guardar_predicciones(ctx.db, X, valores, ctx.datos["modelo_fila"].id)
    return {
        "filas": int(len(X)),
        "productos": int(X["producto_id"].nunique()),
        "semanas": semanas,
        "demanda_total": round(float(valores.sum()), 2),
    }


def _recalcular_rop(ctx: Contexto) -> dict:
    predict.recalcular_rop(ctx.db)
    total = len(ctx.db.scalars(select(ParametroROP.id)).all())
    return {"productos_con_rop": total}


def _generar_sugerencias(ctx: Contexto) -> dict:
    antes = len(ctx.db.scalars(select(SugerenciaReabastecimiento.id)).all())
    predict.generar_sugerencias(ctx.db)
    despues = len(ctx.db.scalars(select(SugerenciaReabastecimiento.id)).all())
    return {"nuevas": despues - antes}


def pipeline_prediccion() -> Pipeline:
    return Pipeline("PREDICCION", [
        Nodo("actualizar_demanda", "Incorpora las ventas más recientes a la serie",
             _actualizar_demanda),
        Nodo("cargar_modelo", "Carga el modelo activo desde su artefacto",
             _cargar_modelo, ("actualizar_demanda",)),
        Nodo("predecir_horizonte", "Pronóstico recursivo de las próximas semanas",
             _predecir_horizonte, ("cargar_modelo",)),
        Nodo("recalcular_rop", "Punto de reorden y stock de seguridad por producto",
             _recalcular_rop, ("predecir_horizonte",)),
        Nodo("generar_sugerencias", "Sugiere producir lo que cayó al punto de reorden",
             _generar_sugerencias, ("recalcular_rop",)),
    ])
