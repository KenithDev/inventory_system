"""Predicción diaria, ROP predictivo y sugerencias de reabastecimiento."""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import joblib
import numpy as np
import pandas as pd
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.semanas import semana_iso_de
from app.ml.etl import CODIGO_PRODUCCION
from app.models import (
    DemandaHistorica,
    ModeloML,
    MovimientoInventario,
    ParametroROP,
    PrediccionDemanda,
    Producto,
    StockActual,
    SugerenciaReabastecimiento,
    TipoMovimiento,
)

logger = logging.getLogger(__name__)

Z_95 = Decimal("1.65")
SEMANAS_HORIZONTE = 4
SEMANAS_DESVIACION = 12

LEAD_TIME_VENTANA_DIAS = 182
LEAD_TIME_MIN_INTERVALOS = 3


@dataclass
class LeadTimeInferido:
    dias: int
    origen: str
    dispersion: Decimal | None


def cargar_modelo_activo(modelo_row: ModeloML) -> object | None:
    """Carga el artefacto del modelo activo desde disco. `None` si falla.

    `AttributeError`/`ModuleNotFoundError` cubren artefactos de versiones
    anteriores cuyas clases ya no existen (Croston, media móvil, ingenuo).
    """
    try:
        return joblib.load(modelo_row.ruta_artefacto)
    except (OSError, EOFError, AttributeError, ModuleNotFoundError) as exc:
        logger.warning(
            "No se pudo cargar el artefacto '%s' del modelo activo: %s",
            modelo_row.ruta_artefacto, exc,
        )
        return None


def predecir(modelo: object, X: pd.DataFrame) -> np.ndarray:
    return np.clip(np.asarray(modelo.predict(X)), a_min=0, a_max=None)


def guardar_predicciones(
    db: Session, X: pd.DataFrame, predicciones: np.ndarray, modelo_id: int
) -> None:
    """Upsert por (producto, año, semana ISO, modelo): una predicción vigente."""
    for (producto_id, anio, semana_iso), valor in zip(
        zip(X["producto_id"], X["anio"], X["semana_iso"], strict=True), predicciones, strict=True
    ):
        existente = db.scalar(
            select(PrediccionDemanda).where(
                PrediccionDemanda.producto_id == int(producto_id),
                PrediccionDemanda.anio == int(anio),
                PrediccionDemanda.semana_iso == int(semana_iso),
                PrediccionDemanda.modelo_id == modelo_id,
            )
        )
        if existente is None:
            existente = PrediccionDemanda(
                producto_id=int(producto_id), anio=int(anio), semana_iso=int(semana_iso),
                modelo_id=modelo_id,
            )
            db.add(existente)
        existente.demanda_predicha = round(float(valor), 2)

    db.flush()


def ejecutar(db: Session) -> None:
    """1) predice demanda → 2) recalcula ROP → 3) genera sugerencias.

    Delega en `app.ml.pipeline.pipeline_prediccion`; no registra la ejecución
    (eso lo hace `app.ml.pipeline.ejecutar_prediccion`).
    """
    from app.ml.pipeline import pipeline_prediccion

    pipeline_prediccion().correr(db)


def _desviacion_estandar_reciente(db: Session, producto_id: int, semanas: int) -> float:
    """Desviación estándar de la demanda semanal REAL más reciente."""
    filas = db.scalars(
        select(DemandaHistorica.cantidad_demandada)
        .where(
            DemandaHistorica.producto_id == producto_id,
            DemandaHistorica.origen != "SINTETICO",
        )
        .order_by(DemandaHistorica.anio.desc(), DemandaHistorica.semana_iso.desc())
        .limit(semanas)
    ).all()

    return desviacion_estandar([float(v) for v in filas])


def desviacion_estandar(valores: list[float]) -> float:
    arreglo = np.array(valores, dtype=float)
    if arreglo.size < 2:
        return 0.0
    return float(np.std(arreglo, ddof=1))


def _intervalos_produccion_por_catalogo(
    db: Session, hoy: date
) -> tuple[dict[int, np.ndarray], dict[int, np.ndarray]]:
    """Intervalos en días entre entradas ENT_PRODUCCION consecutivas."""
    desde = hoy - timedelta(days=LEAD_TIME_VENTANA_DIAS)
    filas = db.execute(
        select(
            MovimientoInventario.producto_id,
            Producto.familia_id,
            func.date(MovimientoInventario.fecha_movimiento).label("fecha"),
        )
        .join(Producto, Producto.id == MovimientoInventario.producto_id)
        .join(TipoMovimiento, TipoMovimiento.id == MovimientoInventario.tipo_movimiento_id)
        .where(
            TipoMovimiento.codigo == CODIGO_PRODUCCION,
            MovimientoInventario.fecha_movimiento >= desde,
        )
        .distinct()
    ).all()

    if not filas:
        return {}, {}

    return intervalos_por_catalogo(
        pd.DataFrame(filas, columns=["producto_id", "familia_id", "fecha"])
    )


def intervalos_por_catalogo(
    entradas: pd.DataFrame,
) -> tuple[dict[int, np.ndarray], dict[int, np.ndarray]]:
    """Intervalos por producto y por familia a partir de (producto, familia, fecha)."""
    df = entradas.copy()
    df["fecha"] = pd.to_datetime(df["fecha"])

    def _intervalos(grupo: pd.DataFrame) -> np.ndarray:
        dias = np.sort(grupo["fecha"].unique())
        if dias.size < 2:
            return np.array([])
        return np.diff(dias).astype("timedelta64[D]").astype(float)

    por_producto = {
        int(pid): _intervalos(grupo) for pid, grupo in df.groupby("producto_id")
    }
    por_familia = {
        int(fid): _intervalos(grupo) for fid, grupo in df.groupby("familia_id")
    }
    return por_producto, por_familia


def inferir_lead_time(
    producto: Producto,
    intervalos_propios: np.ndarray | None,
    intervalos_familia: np.ndarray | None,
) -> LeadTimeInferido:
    """Cascada de inferencia del lead time."""
    if producto.lead_time_dias is not None:
        return LeadTimeInferido(dias=producto.lead_time_dias, origen="MANUAL", dispersion=None)

    if intervalos_propios is not None and intervalos_propios.size >= LEAD_TIME_MIN_INTERVALOS:
        dias = float(np.percentile(intervalos_propios, 75))
        dispersion = float(np.std(intervalos_propios, ddof=1))
        return LeadTimeInferido(
            dias=max(1, round(dias)), origen="INFERIDO",
            dispersion=Decimal(str(round(dispersion, 4))),
        )

    if intervalos_familia is not None and intervalos_familia.size >= LEAD_TIME_MIN_INTERVALOS:
        dias = float(np.percentile(intervalos_familia, 75))
        dispersion = float(np.std(intervalos_familia, ddof=1))
        return LeadTimeInferido(
            dias=max(1, round(dias)), origen="HEREDADO",
            dispersion=Decimal(str(round(dispersion, 4))),
        )

    return LeadTimeInferido(dias=settings.lead_time_defecto_dias, origen="DEFECTO", dispersion=None)


def calcular_parametros_rop(
    demanda_semanal: float, sigma_d: float, lt: int
) -> tuple[float, float, float, float]:
    """(demanda diaria, stock de seguridad, punto de reorden, nivel objetivo)."""
    d_hat = float(demanda_semanal) / 7
    stock_seguridad = float(Z_95) * sigma_d * math.sqrt(lt)
    punto_reorden = d_hat * lt + stock_seguridad
    nivel_objetivo = d_hat * (lt + settings.cobertura_objetivo_dias) + stock_seguridad
    return d_hat, stock_seguridad, punto_reorden, nivel_objetivo


def cantidad_a_sugerir(
    nivel_objetivo: Decimal, stock_total: Decimal, stock_maximo: Decimal | None
) -> Decimal:
    """Lo que falta para llegar al nivel objetivo, sin pasar del stock máximo."""
    objetivo = nivel_objetivo
    if stock_maximo is not None:
        objetivo = min(objetivo, stock_maximo)
    return max(Decimal("0"), objetivo - stock_total)


def recalcular_rop(db: Session, hoy: date | None = None) -> None:
    """Recalcula el punto de reorden y el nivel objetivo de cada producto."""
    fecha = hoy or datetime.now(ZoneInfo(settings.tz)).date()
    semana_actual = semana_iso_de(fecha)

    modelo_activo_id = db.scalar(select(ModeloML.id).where(ModeloML.activo.is_(True)))
    if modelo_activo_id is None:
        logger.warning("No hay modelo activo; no se puede recalcular el ROP.")
        return

    df = pd.DataFrame(
        db.execute(
            select(
                PrediccionDemanda.producto_id,
                PrediccionDemanda.anio,
                PrediccionDemanda.semana_iso,
                PrediccionDemanda.demanda_predicha,
            ).where(PrediccionDemanda.modelo_id == modelo_activo_id)
        ).all(),
        columns=["producto_id", "anio", "semana_iso", "demanda_predicha"],
    )
    if df.empty:
        logger.warning("No hay predicciones del modelo activo; no se puede recalcular el ROP.")
        return

    vigente = df[
        (df["anio"] > semana_actual.anio)
        | ((df["anio"] == semana_actual.anio) & (df["semana_iso"] >= semana_actual.semana))
    ]
    if vigente.empty:
        logger.warning("Las predicciones existentes ya son todas de semanas pasadas.")
        return

    demanda_semanal_por_producto = vigente.groupby("producto_id")["demanda_predicha"].mean()
    intervalos_por_producto, intervalos_por_familia = _intervalos_produccion_por_catalogo(
        db, fecha
    )

    for producto_id, demanda_semanal in demanda_semanal_por_producto.items():
        producto = db.get(Producto, int(producto_id))
        if producto is None:
            continue

        lt_inferido = inferir_lead_time(
            producto,
            intervalos_por_producto.get(int(producto_id)),
            intervalos_por_familia.get(producto.familia_id),
        )
        lt = lt_inferido.dias

        sigma_d = _desviacion_estandar_reciente(db, int(producto_id), SEMANAS_DESVIACION)
        d_hat, stock_seguridad, punto_reorden, nivel_objetivo = calcular_parametros_rop(
            float(demanda_semanal), sigma_d, lt
        )

        fila_rop = db.scalar(select(ParametroROP).where(ParametroROP.producto_id == producto_id))
        if fila_rop is None:
            fila_rop = ParametroROP(producto_id=int(producto_id))
            db.add(fila_rop)

        fila_rop.demanda_diaria_estimada = Decimal(str(round(d_hat, 4)))
        fila_rop.desviacion_estandar_demanda = Decimal(str(round(sigma_d, 4)))
        fila_rop.lead_time_dias = lt
        fila_rop.origen_lead_time = lt_inferido.origen
        fila_rop.dispersion_lead_time = lt_inferido.dispersion
        fila_rop.z_valor = Z_95
        fila_rop.stock_seguridad = Decimal(str(round(stock_seguridad, 2)))
        fila_rop.punto_reorden = Decimal(str(round(punto_reorden, 2)))
        fila_rop.nivel_objetivo = Decimal(str(round(nivel_objetivo, 2)))

    db.flush()


def generar_sugerencias(db: Session, hoy: date | None = None) -> None:
    """Sugiere reabastecimiento cuando el stock cae al punto de reorden o menos."""
    fecha = hoy or datetime.now(ZoneInfo(settings.tz)).date()

    parametros = db.scalars(
        select(ParametroROP).where(ParametroROP.punto_reorden.is_not(None))
    ).all()

    for parametro in parametros:
        # Las latas de cajas ya abiertas también son existencia: sin
        # contarlas, un producto con 200 unidades sueltas y ninguna caja
        # cerrada parecía agotado y disparaba una producción innecesaria.
        producto_actual = db.get(Producto, parametro.producto_id)
        por_caja = (producto_actual.unidades_por_caja or 0) if producto_actual else 0

        cajas, sueltas = db.execute(
            select(
                func.coalesce(func.sum(StockActual.cantidad), 0),
                func.coalesce(func.sum(StockActual.unidades_sueltas), 0),
            ).where(StockActual.producto_id == parametro.producto_id)
        ).one()

        stock_total = Decimal(cajas)
        if por_caja > 0 and sueltas:
            stock_total += Decimal(int(sueltas)) / Decimal(por_caja)

        if stock_total > parametro.punto_reorden:
            continue

        ya_pendiente = db.scalar(
            select(SugerenciaReabastecimiento.id).where(
                SugerenciaReabastecimiento.producto_id == parametro.producto_id,
                SugerenciaReabastecimiento.estado == "PENDIENTE",
                # Una sugerencia histórica no debe frenar el aviso de hoy.
                SugerenciaReabastecimiento.fecha_corte.is_(None),
            )
        )
        if ya_pendiente is not None:
            continue

        producto = db.get(Producto, parametro.producto_id)
        if producto is None:
            continue

        lt = parametro.lead_time_dias or settings.lead_time_defecto_dias
        if parametro.nivel_objetivo is None:
            continue
        cantidad_sugerida = cantidad_a_sugerir(
            parametro.nivel_objetivo, stock_total, producto.stock_maximo
        )

        demanda_diaria = parametro.demanda_diaria_estimada or Decimal("0")
        db.add(
            SugerenciaReabastecimiento(
                producto_id=parametro.producto_id,
                cantidad_sugerida=cantidad_sugerida.quantize(Decimal("0.01")),
                stock_actual_momento=stock_total,
                punto_reorden_momento=parametro.punto_reorden,
                demanda_predicha_momento=(demanda_diaria * 7).quantize(Decimal("0.01")),
                fecha_propuesta=fecha + timedelta(days=lt),
            )
        )

    db.flush()
