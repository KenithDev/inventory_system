from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

import numpy as np
import pandas as pd
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.semanas import semana_iso_de
from app.ml import etl, features, predict, train
from app.models import (
    MovimientoInventario,
    Producto,
    SugerenciaReabastecimiento,
    TipoMovimiento,
)

logger = logging.getLogger(__name__)


@dataclass
class ParametrosVigentes:
    demanda_semanal: float
    punto_reorden: Decimal
    nivel_objetivo: Decimal
    lead_time_dias: int


def _cuantizar(valor: float | Decimal) -> Decimal:
    return Decimal(str(round(float(valor), 2))).quantize(Decimal("0.01"))


def lunes_entre(desde: date, hasta: date) -> list[date]:
    cursor = desde + timedelta(days=(7 - desde.weekday()) % 7)
    lunes = []
    while cursor <= hasta:
        lunes.append(cursor)
        cursor += timedelta(days=7)
    return lunes


def primera_fecha(db: Session) -> date | None:
    primera = db.scalar(select(func.min(MovimientoInventario.fecha_movimiento)))
    return primera.date() if primera is not None else None


def leer_movimientos(db: Session) -> pd.DataFrame:
    filas = db.execute(
        select(
            MovimientoInventario.producto_id,
            Producto.familia_id,
            Producto.unidades_por_caja,
            TipoMovimiento.codigo,
            TipoMovimiento.naturaleza,
            MovimientoInventario.cantidad,
            MovimientoInventario.unidades,
            MovimientoInventario.fecha_movimiento,
        )
        .join(TipoMovimiento, TipoMovimiento.id == MovimientoInventario.tipo_movimiento_id)
        .join(Producto, Producto.id == MovimientoInventario.producto_id)
    ).all()
    columnas = [
        "producto_id", "familia_id", "por_caja", "codigo", "naturaleza",
        "cantidad", "unidades", "fecha_movimiento",
    ]
    df = pd.DataFrame(filas, columns=columnas)
    df["cantidad"] = df["cantidad"].astype(float)
    df["unidades"] = df["unidades"].astype(float)
    df["por_caja"] = df["por_caja"].astype(float).fillna(0.0)
    df["fecha"] = df["fecha_movimiento"].apply(lambda f: f.date())
    df["signo"] = np.where(df["naturaleza"] == "+", 1.0, -1.0)
    df["cajas_equivalentes"] = df["cantidad"] + np.where(
        df["por_caja"] > 0, df["unidades"] / df["por_caja"].replace(0, np.nan), 0.0
    )
    return df


def stock_a_la_fecha(movimientos: pd.DataFrame, corte: date) -> dict[int, float]:
    pasado = movimientos[movimientos["fecha"] < corte]
    saldos = (pasado["signo"] * pasado["cajas_equivalentes"]).groupby(pasado["producto_id"]).sum()
    return {int(pid): float(valor) for pid, valor in saldos.items()}


def _evaluar_y_entrenar(
    entrenable: pd.DataFrame, n_splits: int
) -> tuple[str, dict[str, dict[str, float]], object]:
    splits = train.walk_forward_splits(entrenable, n_splits=n_splits)
    metricas = {}
    for algoritmo in train.ALGORITMOS:
        evaluacion = train.evaluar_algoritmo(algoritmo, splits)
        if evaluacion:
            metricas[algoritmo] = evaluacion["metricas"]
    ganador = train.seleccionar_ganador(metricas)
    modelo, _ = train.entrenar_final(ganador, entrenable)
    return ganador, metricas, modelo


def _actualizar_parametros(
    vigentes: dict[int, ParametrosVigentes],
    predicciones: pd.Series,
    demanda: pd.DataFrame,
    pasado: pd.DataFrame,
    corte: date,
    productos: dict[int, Producto],
) -> None:
    ventana = corte - timedelta(days=predict.LEAD_TIME_VENTANA_DIAS)
    entradas = pasado[
        (pasado["codigo"] == etl.CODIGO_PRODUCCION) & (pasado["fecha"] >= ventana)
    ][["producto_id", "familia_id", "fecha"]].drop_duplicates()
    intervalos_producto, intervalos_familia = (
        predict.intervalos_por_catalogo(entradas) if not entradas.empty else ({}, {})
    )

    for producto_id, demanda_semanal in predicciones.items():
        producto = productos.get(int(producto_id))
        if producto is None:
            continue
        lead_time = predict.inferir_lead_time(
            producto,
            intervalos_producto.get(int(producto_id)),
            intervalos_familia.get(producto.familia_id),
        )
        serie = demanda[demanda["producto_id"] == producto_id].sort_values(["anio", "semana_iso"])
        recientes = list(serie["cantidad_demandada"].tail(predict.SEMANAS_DESVIACION))
        sigma = predict.desviacion_estandar(recientes)
        _, _, punto_reorden, nivel_objetivo = predict.calcular_parametros_rop(
            float(demanda_semanal), sigma, lead_time.dias
        )
        vigentes[int(producto_id)] = ParametrosVigentes(
            demanda_semanal=float(demanda_semanal),
            punto_reorden=_cuantizar(punto_reorden),
            nivel_objetivo=_cuantizar(nivel_objetivo),
            lead_time_dias=lead_time.dias,
        )


def ejecutar(
    db: Session, desde: date, hasta: date, n_splits: int = 4,
) -> list[SugerenciaReabastecimiento]:
    """Calcula las filas sin escribir nada; `guardar` es quien las inserta."""
    movimientos = leer_movimientos(db)
    productos = {p.id: p for p in db.scalars(select(Producto)).all()}
    familias = {pid: p.familia_id for pid, p in productos.items()}
    especies = {pid: p.especie_id for pid, p in productos.items()}

    vigentes: dict[int, ParametrosVigentes] = {}
    bajo_rop: set[int] = set()
    filas: list[SugerenciaReabastecimiento] = []
    algoritmo, mase, semanas_entrenamiento = None, None, 0

    for corte in lunes_entre(desde, hasta):
        pasado = movimientos[movimientos["fecha"] < corte]
        ventas = pasado[pasado["codigo"] == etl.CODIGO_VENTA]
        if ventas.empty:
            logger.info("Corte %s: todavía no hay ventas.", corte)
            continue

        demanda = etl.demanda_semanal(
            ventas[["producto_id", "cajas_equivalentes", "fecha_movimiento"]].rename(
                columns={"cajas_equivalentes": "cantidad"}
            )
        ).sort_values(["producto_id", "anio", "semana_iso"]).reset_index(drop=True)
        produccion = features.produccion_semanal(
            pasado[pasado["codigo"] == etl.CODIGO_PRODUCCION][
                ["producto_id", "cantidad", "fecha_movimiento"]
            ]
        )
        entrenable = features.ensamblar_features(
            demanda, produccion, familias, especies
        ).dropna(subset=["target", "producto_id", "familia_id"])

        semanas = int(entrenable[["anio", "semana_iso"]].drop_duplicates().shape[0])
        if semanas < n_splits + 1:
            logger.info("Corte %s: solo %s semanas para entrenar.", corte, semanas)
            continue

        algoritmo, metricas, modelo = _evaluar_y_entrenar(entrenable, n_splits)
        mase = metricas[algoritmo]["mase"]
        semanas_entrenamiento = semanas

        X = features.horizonte_desde_serie(
            demanda, familias, especies, features.ultima_produccion_por_producto(produccion),
            predict.SEMANAS_HORIZONTE, modelo,
        )
        X["demanda_predicha"] = np.round(predict.predecir(modelo, X), 2)
        semana = semana_iso_de(corte)
        vigente = X[
            (X["anio"] > semana.anio)
            | ((X["anio"] == semana.anio) & (X["semana_iso"] >= semana.semana))
        ]
        if not vigente.empty:
            _actualizar_parametros(
                vigentes, vigente.groupby("producto_id")["demanda_predicha"].mean(),
                demanda, pasado, corte, productos,
            )

        stock = stock_a_la_fecha(movimientos, corte)
        for producto_id, parametros in vigentes.items():
            existencia = _cuantizar(stock.get(producto_id, 0.0))
            if existencia > parametros.punto_reorden:
                bajo_rop.discard(producto_id)
                continue
            filas.append(
                SugerenciaReabastecimiento(
                    fecha_corte=corte,
                    producto_id=producto_id,
                    stock_actual_momento=existencia,
                    punto_reorden_momento=parametros.punto_reorden,
                    demanda_predicha_momento=_cuantizar(parametros.demanda_semanal),
                    cantidad_sugerida=_cuantizar(
                        predict.cantidad_a_sugerir(
                            parametros.nivel_objetivo, existencia,
                            productos[producto_id].stock_maximo,
                        )
                    ),
                    fecha_propuesta=corte + timedelta(days=parametros.lead_time_dias),
                    es_nueva=producto_id not in bajo_rop,
                    algoritmo=algoritmo,
                    mase=(
                        Decimal(str(round(mase, 4)))
                        if mase is not None and np.isfinite(mase) else None
                    ),
                    semanas_entrenamiento=semanas_entrenamiento,
                )
            )
            bajo_rop.add(producto_id)

    return filas


def guardar(db: Session, filas: list[SugerenciaReabastecimiento]) -> tuple[int, int]:
    """Inserta las filas calculadas; devuelve (insertadas, omitidas).

    Se puede repetir: omite lo ya guardado y lo que el job diario ya sugirió igual.
    """
    existentes = db.execute(
        select(
            SugerenciaReabastecimiento.producto_id,
            SugerenciaReabastecimiento.fecha_corte,
            SugerenciaReabastecimiento.cantidad_sugerida,
            SugerenciaReabastecimiento.punto_reorden_momento,
        )
    ).all()
    guardadas = {(e.producto_id, e.fecha_corte) for e in existentes if e.fecha_corte}
    del_job = {
        (e.producto_id, e.cantidad_sugerida, e.punto_reorden_momento)
        for e in existentes if e.fecha_corte is None
    }

    insertadas, omitidas = 0, 0
    for fila in filas:
        if (fila.producto_id, fila.fecha_corte) in guardadas or (
            fila.producto_id, fila.cantidad_sugerida, fila.punto_reorden_momento
        ) in del_job:
            omitidas += 1
            continue
        db.add(fila)
        insertadas += 1
    db.flush()
    return insertadas, omitidas
