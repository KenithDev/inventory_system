"""Construcción de features para el pronóstico de demanda.  RF08."""
from __future__ import annotations

import logging

import numpy as np
import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.semanas import SemanaISO, semana_iso_de
from app.ml.etl import CODIGO_PRODUCCION
from app.models import (
    DemandaHistorica,
    FeatureDemanda,
    MovimientoInventario,
    Producto,
    TipoMovimiento,
)

logger = logging.getLogger(__name__)

FEATURES = [
    "lag_1", "lag_2", "lag_4", "lag_8",
    "media_movil_4", "media_movil_8",
    "semanas_desde_ultima_venta",
    "mes", "trimestre", "semana_del_anio",
    "cantidad_producida", "familia_id", "especie_id",
]


def _siguiente_semana(anio: int, semana_iso: int) -> tuple[int, int]:
    """(anio, semana_iso) de la semana ISO inmediatamente posterior."""
    fecha_siguiente = SemanaISO(anio, semana_iso).fecha_fin_exclusiva
    siguiente = SemanaISO(fecha_siguiente.isocalendar()[0], fecha_siguiente.isocalendar()[1])
    return siguiente.anio, siguiente.semana


def _demanda_historica_df(db: Session) -> pd.DataFrame:
    filas = db.execute(
        select(
            DemandaHistorica.producto_id, DemandaHistorica.anio, DemandaHistorica.semana_iso,
            DemandaHistorica.cantidad_demandada,
        )
    ).all()
    df = pd.DataFrame(
        filas, columns=["producto_id", "anio", "semana_iso", "cantidad_demandada"]
    )
    df["cantidad_demandada"] = df["cantidad_demandada"].astype(float)
    return df.sort_values(["producto_id", "anio", "semana_iso"]).reset_index(drop=True)


def _cantidad_producida_por_semana(db: Session) -> pd.DataFrame:
    """Unidades entradas por producción (ENT_PRODUCCION), agregadas por semana ISO."""
    filas = db.execute(
        select(
            MovimientoInventario.producto_id,
            MovimientoInventario.cantidad,
            MovimientoInventario.fecha_movimiento,
        )
        .join(TipoMovimiento, TipoMovimiento.id == MovimientoInventario.tipo_movimiento_id)
        .where(TipoMovimiento.codigo == CODIGO_PRODUCCION)
    ).all()

    return produccion_semanal(
        pd.DataFrame(filas, columns=["producto_id", "cantidad", "fecha_movimiento"])
    )


def produccion_semanal(entradas: pd.DataFrame) -> pd.DataFrame:
    """Agrega entradas de producción (producto, cantidad, fecha) por semana ISO."""
    columnas = ["producto_id", "anio", "semana_iso", "cantidad_producida"]
    if entradas.empty:
        return pd.DataFrame(columns=columnas)

    df = entradas.copy()
    semanas = df["fecha_movimiento"].apply(lambda f: semana_iso_de(f.date()))
    df["anio"] = semanas.apply(lambda s: s.anio)
    df["semana_iso"] = semanas.apply(lambda s: s.semana)
    df["cantidad"] = df["cantidad"].astype(float)

    return (
        df.groupby(["producto_id", "anio", "semana_iso"], as_index=False)["cantidad"]
        .sum()
        .rename(columns={"cantidad": "cantidad_producida"})
    )


def _semanas_desde_ultima_venta(df: pd.DataFrame) -> pd.Series:
    """Semanas consecutivas ANTERIORES a cada fila con demanda cero."""
    anterior = df.groupby("producto_id")["cantidad_demandada"].shift(1)
    vendio_anterior = anterior > 0
    racha = vendio_anterior.groupby(df["producto_id"]).cumsum()
    conteo = vendio_anterior.groupby([df["producto_id"], racha]).cumcount()

    resultado = conteo.astype(float)
    resultado[anterior.isna()] = float("nan")
    return resultado


def _con_lags_y_calendario(df: pd.DataFrame) -> pd.DataFrame:
    """Calcula lags y medias móviles POR PRODUCTO, sobre una serie ya ordenada."""
    df = df.copy()
    agrupado = df.groupby("producto_id")["cantidad_demandada"]

    df["lag_1"] = agrupado.shift(1)
    df["lag_2"] = agrupado.shift(2)
    df["lag_4"] = agrupado.shift(4)
    df["lag_8"] = agrupado.shift(8)
    df["media_movil_4"] = agrupado.shift(1).groupby(df["producto_id"]).rolling(4).mean().values
    df["media_movil_8"] = agrupado.shift(1).groupby(df["producto_id"]).rolling(8).mean().values
    df["semanas_desde_ultima_venta"] = _semanas_desde_ultima_venta(df)

    semanas = df.apply(lambda f: SemanaISO(int(f["anio"]), int(f["semana_iso"])), axis=1)
    df["mes"] = semanas.apply(lambda s: s.fecha_inicio.month)
    df["trimestre"] = df["mes"].apply(lambda m: (m - 1) // 3 + 1)
    df["semana_del_anio"] = df["semana_iso"]

    return df


def ensamblar_features(
    demanda: pd.DataFrame,
    produccion: pd.DataFrame,
    familias: dict[int, int | None],
    especies: dict[int, int | None],
) -> pd.DataFrame:
    """Filas de entrenamiento a partir de una serie ya ordenada, sin tocar la base."""
    con_features = _con_lags_y_calendario(demanda)

    # `cantidad_producida` es la producción de la semana ANTERIOR. Con la de
    # la misma semana el modelo aprendía de un dato que no existe al momento
    # de predecir (el horizonte lo tenía siempre en 0): entrenaba con una
    # pista que en producción nunca recibía.
    con_features = con_features.merge(
        produccion, on=["producto_id", "anio", "semana_iso"], how="left"
    )
    con_features["cantidad_producida"] = (
        con_features["cantidad_producida"].astype(float).fillna(0.0)
        .groupby(con_features["producto_id"]).shift(1).fillna(0.0)
    )

    con_features["familia_id"] = con_features["producto_id"].map(familias)
    con_features["especie_id"] = con_features["producto_id"].map(especies)

    con_features["target"] = con_features["cantidad_demandada"]

    return con_features[["producto_id", "anio", "semana_iso", *FEATURES, "target"]]


def construir_features(db: Session) -> pd.DataFrame:
    """Reconstruye `features_demanda` a partir de toda `demanda_historica`."""
    demanda = _demanda_historica_df(db)
    if demanda.empty:
        logger.warning("demanda_historica está vacía; no hay nada que construir.")
        return pd.DataFrame(columns=["producto_id", "anio", "semana_iso", *FEATURES, "target"])

    familias = dict(db.execute(select(Producto.id, Producto.familia_id)).all())
    especies = dict(db.execute(select(Producto.id, Producto.especie_id)).all())
    resultado = ensamblar_features(
        demanda, _cantidad_producida_por_semana(db), familias, especies
    )

    for fila in resultado.itertuples(index=False):
        existente = db.scalar(
            select(FeatureDemanda).where(
                FeatureDemanda.producto_id == fila.producto_id,
                FeatureDemanda.anio == fila.anio,
                FeatureDemanda.semana_iso == fila.semana_iso,
            )
        )
        if existente is None:
            existente = FeatureDemanda(
                producto_id=fila.producto_id, anio=fila.anio, semana_iso=fila.semana_iso,
            )
            db.add(existente)
        for columna in FEATURES:
            valor = getattr(fila, columna)
            setattr(existente, columna, None if pd.isna(valor) else valor)
        existente.target = fila.target

    db.flush()
    return resultado


def _semanas_desde_ultima_venta_final(historia: list[float]) -> float | None:
    """Semanas sin venta, contadas hacia atrás desde el final de `historia`."""
    if not historia:
        return None
    conteo = 0
    for valor in reversed(historia):
        if valor > 0:
            return float(conteo)
        conteo += 1
    return float(conteo)


def _ultima_produccion_por_producto(db: Session) -> dict[int, float]:
    """Producción de la última semana con entradas ENT_PRODUCCION, por producto."""
    return ultima_produccion_por_producto(_cantidad_producida_por_semana(db))


def ultima_produccion_por_producto(produccion: pd.DataFrame) -> dict[int, float]:
    if produccion.empty:
        return {}
    ultima = produccion.sort_values(["anio", "semana_iso"]).groupby("producto_id").tail(1)
    return {int(f.producto_id): float(f.cantidad_producida) for f in ultima.itertuples()}


def construir_features_horizonte(
    db: Session, semanas: int = 4, modelo: object | None = None
) -> pd.DataFrame:
    """Features de las próximas `semanas`, sin target, para `predict.py`.

    Con `modelo`, el horizonte es RECURSIVO: la predicción de la semana 1 entra
    como lag de la semana 2, y así sucesivamente. Sin él, las cuatro semanas
    repiten los lags de la última semana real (lo que veía el modelo antes).
    `semanas_desde_ultima_venta` cuenta solo ventas observadas en ambos casos:
    el horizonte nunca da por hecha una venta que no ocurrió.
    """
    demanda = _demanda_historica_df(db)
    if demanda.empty:
        logger.warning("demanda_historica está vacía; no hay horizonte que construir.")
        return pd.DataFrame(columns=["producto_id", "anio", "semana_iso", *FEATURES])

    familias = dict(db.execute(select(Producto.id, Producto.familia_id)).all())
    especies = dict(db.execute(select(Producto.id, Producto.especie_id)).all())
    return horizonte_desde_serie(
        demanda, familias, especies, _ultima_produccion_por_producto(db), semanas, modelo
    )


def horizonte_desde_serie(
    demanda: pd.DataFrame,
    familias: dict[int, int | None],
    especies: dict[int, int | None],
    ultima_produccion: dict[int, float],
    semanas: int = 4,
    modelo: object | None = None,
) -> pd.DataFrame:
    """Horizonte de `construir_features_horizonte` a partir de una serie en memoria."""
    columnas = ["producto_id", "anio", "semana_iso", *FEATURES]
    estados = []
    for producto_id, serie in demanda.groupby("producto_id"):
        serie = serie.sort_values(["anio", "semana_iso"]).reset_index(drop=True)
        historia = list(serie["cantidad_demandada"])
        estados.append({
            "producto_id": producto_id,
            "historia": historia,
            "sin_venta": _semanas_desde_ultima_venta_final(historia),
            "anio": int(serie.iloc[-1]["anio"]),
            "semana": int(serie.iloc[-1]["semana_iso"]),
        })

    def _lag(valores: list[float], n: int) -> float | None:
        return valores[-n] if len(valores) >= n else None

    bloques = []
    for i in range(semanas):
        filas_paso = []
        for estado in estados:
            estado["anio"], estado["semana"] = _siguiente_semana(estado["anio"], estado["semana"])
            historia = estado["historia"]
            mes_actual = SemanaISO(estado["anio"], estado["semana"]).fecha_inicio.month
            filas_paso.append({
                "producto_id": estado["producto_id"],
                "anio": estado["anio"],
                "semana_iso": estado["semana"],
                "lag_1": _lag(historia, 1), "lag_2": _lag(historia, 2),
                "lag_4": _lag(historia, 4), "lag_8": _lag(historia, 8),
                "media_movil_4": sum(historia[-4:]) / len(historia[-4:]) if historia else None,
                "media_movil_8": sum(historia[-8:]) / len(historia[-8:]) if historia else None,
                "semanas_desde_ultima_venta": (
                    None if estado["sin_venta"] is None else estado["sin_venta"] + i
                ),
                "mes": mes_actual,
                "trimestre": (mes_actual - 1) // 3 + 1,
                "semana_del_anio": estado["semana"],
                # Solo la primera semana conoce la producción "anterior"; más
                # allá se asume que no entra producción nueva.
                "cantidad_producida": (
                    ultima_produccion.get(int(estado["producto_id"]), 0.0) if i == 0 else 0.0
                ),
                "familia_id": familias.get(estado["producto_id"]),
                "especie_id": especies.get(estado["producto_id"]),
            })
        paso = pd.DataFrame(filas_paso, columns=columnas)
        # Con menos de 8 semanas `lag_8` viene todo en None: quedaría como columna
        # object, y XGBoost la rechaza.
        paso[FEATURES] = paso[FEATURES].apply(pd.to_numeric)

        if modelo is not None:
            predichos = np.clip(np.asarray(modelo.predict(paso), dtype=float), 0, None)
            for estado, valor in zip(estados, predichos, strict=True):
                estado["historia"] = [*estado["historia"], float(valor)]
        bloques.append(paso)

    return pd.concat(bloques, ignore_index=True)[columnas]
