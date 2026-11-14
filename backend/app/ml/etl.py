"""ETL — construcción y bootstrap de la serie de demanda histórica.  RF08."""
from __future__ import annotations

import logging
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.semanas import SemanaISO, semana_iso_de, semanas_iso_en_rango
from app.models import DemandaHistorica, MovimientoInventario, Producto, TipoMovimiento

logger = logging.getLogger(__name__)

CODIGO_VENTA = "SAL_VENTA"
CODIGO_PRODUCCION = "ENT_PRODUCCION"

COLUMNAS_DEMANDA = ["producto_id", "anio", "semana_iso", "cantidad_demandada"]


def _inicio_semana(anio: int, semana_iso: int) -> datetime:
    fecha = SemanaISO(anio, semana_iso).fecha_inicio
    return datetime.combine(fecha, datetime.min.time(), tzinfo=ZoneInfo(settings.tz))


def _rejilla_completa(agregado: pd.DataFrame) -> pd.DataFrame:
    """Expande cada producto con ceros desde su primera venta hasta la última
    semana con ventas de CUALQUIER producto.

    Antes cada serie terminaba en la última venta de ese producto: uno que no
    vendía desde hacía diez semanas recibía un "pronóstico" para semanas ya
    pasadas, y su racha de semanas sin venta nunca llegaba a los features.
    """
    fechas_inicio = agregado.apply(
        lambda f: SemanaISO(int(f["anio"]), int(f["semana_iso"])).fecha_inicio, axis=1
    )
    hasta = fechas_inicio.max()

    filas_grid = []
    for producto_id, grupo in agregado.groupby("producto_id"):
        desde = fechas_inicio[grupo.index].min()
        mapa_ventas = {
            (int(f.anio), int(f.semana_iso)): float(f.cantidad_demandada)
            for f in grupo.itertuples(index=False)
        }
        for semana in semanas_iso_en_rango(desde, hasta):
            clave = (semana.anio, semana.semana)
            filas_grid.append(
                {
                    "producto_id": producto_id,
                    "anio": semana.anio,
                    "semana_iso": semana.semana,
                    "cantidad_demandada": mapa_ventas.get(clave, 0.0),
                }
            )
    return pd.DataFrame(filas_grid, columns=COLUMNAS_DEMANDA)


def demanda_semanal(ventas: pd.DataFrame) -> pd.DataFrame:
    """Serie semanal por producto a partir de ventas (producto, cantidad, fecha)."""
    df = ventas.copy()
    semanas = df["fecha_movimiento"].apply(lambda f: semana_iso_de(f.date()))
    df["anio"] = semanas.apply(lambda s: s.anio)
    df["semana_iso"] = semanas.apply(lambda s: s.semana)
    df["cantidad"] = df["cantidad"].astype(float)

    ventas_dispersas = (
        df.groupby(["producto_id", "anio", "semana_iso"], as_index=False)["cantidad"]
        .sum()
        .rename(columns={"cantidad": "cantidad_demandada"})
    )
    return _rejilla_completa(ventas_dispersas)


def construir_demanda_historica(db: Session) -> pd.DataFrame:
    """Agrega las ventas del kardex por producto y semana ISO, y hace upsert."""
    # La demanda se mide en CAJAS. Una venta por unidad suelta lleva
    # `cantidad = 0` y la salida en `unidades`: sin convertirla, esas ventas
    # entrarían como demanda cero y el modelo subestimaría los productos que
    # más se venden al detalle.
    cajas_equivalentes = MovimientoInventario.cantidad + (
        MovimientoInventario.unidades
        / func.nullif(func.coalesce(Producto.unidades_por_caja, 0), 0)
    )

    filas = db.execute(
        select(
            MovimientoInventario.producto_id,
            func.coalesce(cajas_equivalentes, MovimientoInventario.cantidad),
            MovimientoInventario.fecha_movimiento,
        )
        .join(TipoMovimiento, TipoMovimiento.id == MovimientoInventario.tipo_movimiento_id)
        .join(Producto, Producto.id == MovimientoInventario.producto_id)
        .where(TipoMovimiento.codigo == CODIGO_VENTA)
    ).all()

    if not filas:
        logger.info("No hay movimientos '%s' en el kardex todavía.", CODIGO_VENTA)
        return pd.DataFrame(columns=COLUMNAS_DEMANDA)

    df = pd.DataFrame(filas, columns=["producto_id", "cantidad", "fecha_movimiento"])
    agregado = demanda_semanal(df)

    for fila in agregado.itertuples(index=False):
        existente = db.scalar(
            select(DemandaHistorica).where(
                DemandaHistorica.producto_id == fila.producto_id,
                DemandaHistorica.anio == fila.anio,
                DemandaHistorica.semana_iso == fila.semana_iso,
            )
        )
        if existente is None:
            existente = DemandaHistorica(
                producto_id=fila.producto_id, anio=fila.anio, semana_iso=fila.semana_iso,
            )
            db.add(existente)
        existente.cantidad_demandada = fila.cantidad_demandada
        existente.origen = "SISTEMA"
        existente.fecha_inicio_semana = _inicio_semana(fila.anio, fila.semana_iso)

    db.flush()
    return agregado[COLUMNAS_DEMANDA]


def cargar_excel_historico(ruta_excel: str) -> pd.DataFrame:
    """Lee el resumen mensual de fábrica y lo pasa de formato ancho a largo."""
    hojas = pd.read_excel(ruta_excel, sheet_name=["2026", "Hoja4"])

    bloques = []
    for nombre_hoja, tabla in hojas.items():
        anio = 2026 if nombre_hoja == "2026" else 2025
        columnas_mes = [c for c in tabla.columns if c not in ("producto", "tipo")]
        largo = tabla.melt(
            id_vars=["producto", "tipo"], value_vars=columnas_mes,
            var_name="mes_nombre", value_name="cantidad",
        )
        largo["anio"] = anio
        bloques.append(largo)

    df = pd.concat(bloques, ignore_index=True)
    df["mes"] = pd.to_datetime(df["mes_nombre"], format="%B", errors="coerce").dt.month

    ancho = df.pivot_table(
        index=["producto", "anio", "mes"], columns="tipo", values="cantidad", aggfunc="sum",
    ).reset_index()
    ancho = ancho.rename(
        columns={"produccion": "cantidad_producida", "venta": "cantidad_vendida"}
    )
    for columna in ("cantidad_producida", "cantidad_vendida"):
        if columna not in ancho.columns:
            ancho[columna] = 0.0

    return ancho[["producto", "anio", "mes", "cantidad_producida", "cantidad_vendida"]]


def generar_datos_sinteticos(
    db: Session, ruta_excel: str, semanas_objetivo: int = 104, seed: int = 42,
) -> pd.DataFrame:
    """Desagrega el histórico mensual del Excel en semanas sintéticas."""
    rng = np.random.default_rng(seed)
    historico = cargar_excel_historico(ruta_excel)

    mapa_ids = dict(db.execute(select(Producto.codigo_sku, Producto.id)).all())

    filas_generadas = []
    for producto_codigo, grupo in historico.groupby("producto"):
        producto_id = mapa_ids.get(producto_codigo)
        if producto_id is None:
            logger.warning(
                "El código de producto '%s' del Excel no existe en `productos`; se omite.",
                producto_codigo,
            )
            continue
        grupo = grupo.sort_values(["anio", "mes"])
        desviacion_mensual = float(grupo["cantidad_vendida"].std(ddof=0) or 0.0)

        semanas_generadas = 0
        for fila in grupo.itertuples(index=False):
            if semanas_generadas >= semanas_objetivo:
                break
            semanas_del_mes = 4
            reparto_base = float(fila.cantidad_vendida) / semanas_del_mes
            ruido = rng.normal(0, desviacion_mensual * 0.1, size=semanas_del_mes)
            fecha_mes = datetime(int(fila.anio), int(fila.mes), 1)
            for offset in range(semanas_del_mes):
                if semanas_generadas >= semanas_objetivo:
                    break
                fecha_semana = fecha_mes + pd.Timedelta(weeks=offset)
                semana = semana_iso_de(fecha_semana.date())
                cantidad = max(0.0, reparto_base + ruido[offset])
                filas_generadas.append(
                    {
                        "producto": producto_id,
                        "anio": semana.anio,
                        "semana_iso": semana.semana,
                        "cantidad_demandada": round(cantidad, 2),
                    }
                )
                semanas_generadas += 1

    resultado = pd.DataFrame(filas_generadas)
    if resultado.empty:
        logger.warning("El Excel '%s' no generó ninguna semana sintética.", ruta_excel)
        return resultado

    for fila in resultado.itertuples(index=False):
        existente = db.scalar(
            select(DemandaHistorica).where(
                DemandaHistorica.producto_id == fila.producto,
                DemandaHistorica.anio == fila.anio,
                DemandaHistorica.semana_iso == fila.semana_iso,
            )
        )
        if existente is not None:
            continue
        db.add(
            DemandaHistorica(
                producto_id=fila.producto, anio=fila.anio, semana_iso=fila.semana_iso,
                cantidad_demandada=fila.cantidad_demandada, origen="SINTETICO",
                fecha_inicio_semana=_inicio_semana(fila.anio, fila.semana_iso),
            )
        )
    db.flush()
    return resultado
