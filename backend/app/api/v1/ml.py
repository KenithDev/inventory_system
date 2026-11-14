"""Módulo de Machine Learning: estado del modelo, pipeline y pronósticos.  RF08."""
from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.consultas import obtener_o_404
from app.core.database import get_db
from app.core.deps import administrador_o_gerencia, solo_administrador
from app.core.semanas import SemanaISO, semana_iso_de
from app.ml.pipeline import (
    PipelineOcupado,
    ejecutar_entrenamiento,
    ejecutar_prediccion,
    pipeline_entrenamiento,
    pipeline_prediccion,
)
from app.models import DemandaHistorica, EjecucionML, ModeloML, PrediccionDemanda, Producto

router = APIRouter(prefix="/ml", tags=["Machine Learning"])

SEMANAS_SERIE = 26


class NodoSalida(BaseModel):
    nombre: str
    descripcion: str
    depende_de: list[str]
    estado: str | None = None
    duracion_ms: int | None = None
    resumen: dict | None = None
    error: str | None = None


class EjecucionSalida(BaseModel):
    id: int
    pipeline: str
    origen: str
    estado: str
    error: str | None
    modelo_id: int | None
    fecha_inicio: datetime
    fecha_fin: datetime | None
    duracion_ms: int | None
    nodos: list[NodoSalida]


class MetricasSalida(BaseModel):
    mae: float | None
    rmse: float | None
    r2: float | None
    mase: float | None
    #: Demanda predicha ÷ real en la validación (1 = sin sesgo).
    sesgo: float | None = None


class ModeloSalida(BaseModel):
    id: int
    nombre: str
    algoritmo: str
    version: int
    metricas: MetricasSalida
    #: Métricas walk-forward de cada algoritmo que compitió.
    comparacion: dict[str, MetricasSalida]
    semanas_entrenamiento: int | None
    fecha_entrenamiento: datetime


class DatosSalida(BaseModel):
    semanas: int
    productos: int
    desde: str | None
    hasta: str | None


class PrediccionesResumen(BaseModel):
    total: int
    productos: int
    desde: str | None
    hasta: str | None
    generado_en: datetime | None


class EstadoML(BaseModel):
    modelo_activo: ModeloSalida | None
    datos: DatosSalida
    predicciones: PrediccionesResumen
    ultimo_entrenamiento: EjecucionSalida | None
    ultima_prediccion: EjecucionSalida | None
    grafo_entrenamiento: list[NodoSalida]
    grafo_prediccion: list[NodoSalida]


class PuntoSerie(BaseModel):
    anio: int
    semana_iso: int
    etiqueta: str
    inicio_semana: date
    real: float | None
    predicho: float | None


class SerieProducto(BaseModel):
    producto_id: int
    codigo_sku: str
    producto: str
    modelo_id: int | None
    puntos: list[PuntoSerie]


class ProductoPronostico(BaseModel):
    producto_id: int
    codigo_sku: str
    producto: str
    demanda_ultimas_4: float
    pronostico_proximas_4: float
    semanas_con_venta: int


def _etiqueta(anio: int, semana: int) -> str:
    return f"{anio}-S{semana:02d}"


def _metricas(fuente: dict | ModeloML) -> MetricasSalida:
    leer = fuente.get if isinstance(fuente, dict) else (lambda k: getattr(fuente, k, None))
    return MetricasSalida(**{
        k: (None if leer(k) is None else float(leer(k)))
        for k in ("mae", "rmse", "r2", "mase", "sesgo")
    })


def _ejecucion(e: EjecucionML | None) -> EjecucionSalida | None:
    if e is None:
        return None
    duracion = (
        round((e.fecha_fin - e.fecha_inicio).total_seconds() * 1000) if e.fecha_fin else None
    )
    return EjecucionSalida(
        id=e.id, pipeline=e.pipeline, origen=e.origen, estado=e.estado, error=e.error,
        modelo_id=e.modelo_id, fecha_inicio=e.fecha_inicio, fecha_fin=e.fecha_fin,
        duracion_ms=duracion, nodos=[NodoSalida(**n) for n in (e.nodos or [])],
    )


def _ultima(db: Session, pipeline: str) -> EjecucionML | None:
    return db.scalar(
        select(EjecucionML)
        .where(EjecucionML.pipeline == pipeline)
        .order_by(EjecucionML.fecha_inicio.desc(), EjecucionML.id.desc())
        .limit(1)
    )


def _semana_actual() -> SemanaISO:
    return semana_iso_de(datetime.now(ZoneInfo(settings.tz)).date())


def _vigentes(consulta, semana: SemanaISO):
    """Predicciones de la semana en curso en adelante."""
    return consulta.where(
        (PrediccionDemanda.anio > semana.anio)
        | (
            (PrediccionDemanda.anio == semana.anio)
            & (PrediccionDemanda.semana_iso >= semana.semana)
        )
    )


@router.get("/estado", response_model=EstadoML, summary="Estado del módulo de ML")
def estado(db: Session = Depends(get_db), _=Depends(administrador_o_gerencia)) -> EstadoML:
    """Modelo activo, datos disponibles, últimas corridas y estructura del pipeline."""
    modelo = db.scalar(select(ModeloML).where(ModeloML.activo.is_(True)))
    modelo_salida = None
    if modelo is not None:
        comparacion = (modelo.hiperparametros or {}).get("comparacion", {})
        modelo_salida = ModeloSalida(
            id=modelo.id, nombre=modelo.nombre, algoritmo=modelo.algoritmo,
            version=modelo.version, metricas=_metricas(modelo),
            comparacion={a: _metricas(m) for a, m in comparacion.items()},
            semanas_entrenamiento=modelo.semanas_entrenamiento,
            fecha_entrenamiento=modelo.fecha_entrenamiento,
        )

    periodos = db.execute(
        select(DemandaHistorica.anio, DemandaHistorica.semana_iso).distinct()
        .order_by(DemandaHistorica.anio, DemandaHistorica.semana_iso)
    ).all()
    productos = db.scalar(select(func.count(func.distinct(DemandaHistorica.producto_id)))) or 0

    resumen_pred = PrediccionesResumen(total=0, productos=0, desde=None, hasta=None,
                                       generado_en=None)
    if modelo is not None:
        filas = db.execute(
            _vigentes(
                select(
                    PrediccionDemanda.anio, PrediccionDemanda.semana_iso,
                    PrediccionDemanda.producto_id, PrediccionDemanda.fecha_generacion,
                ).where(PrediccionDemanda.modelo_id == modelo.id),
                _semana_actual(),
            ).order_by(PrediccionDemanda.anio, PrediccionDemanda.semana_iso)
        ).all()
        if filas:
            resumen_pred = PrediccionesResumen(
                total=len(filas), productos=len({f.producto_id for f in filas}),
                desde=_etiqueta(filas[0].anio, filas[0].semana_iso),
                hasta=_etiqueta(filas[-1].anio, filas[-1].semana_iso),
                generado_en=max(f.fecha_generacion for f in filas),
            )

    return EstadoML(
        modelo_activo=modelo_salida,
        datos=DatosSalida(
            semanas=len(periodos), productos=productos,
            desde=_etiqueta(*periodos[0]) if periodos else None,
            hasta=_etiqueta(*periodos[-1]) if periodos else None,
        ),
        predicciones=resumen_pred,
        ultimo_entrenamiento=_ejecucion(_ultima(db, "ENTRENAMIENTO")),
        ultima_prediccion=_ejecucion(_ultima(db, "PREDICCION")),
        grafo_entrenamiento=[NodoSalida(**n) for n in pipeline_entrenamiento().grafo()],
        grafo_prediccion=[NodoSalida(**n) for n in pipeline_prediccion().grafo()],
    )


@router.get("/ejecuciones", response_model=list[EjecucionSalida], summary="Historial de corridas")
def ejecuciones(
    limite: int = 20, db: Session = Depends(get_db), _=Depends(administrador_o_gerencia),
) -> list[EjecucionSalida]:
    filas = db.scalars(
        select(EjecucionML)
        .order_by(EjecucionML.fecha_inicio.desc(), EjecucionML.id.desc())
        .limit(max(1, min(limite, 100)))
    ).all()
    return [_ejecucion(e) for e in filas]


def _correr(db: Session, funcion) -> EjecucionML:
    try:
        ejecucion = funcion(db, origen="MANUAL")
    except PipelineOcupado as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    db.commit()
    return ejecucion


@router.post("/entrenar", response_model=list[EjecucionSalida], summary="Reentrenar ahora")
def entrenar(
    db: Session = Depends(get_db), _=Depends(solo_administrador),
) -> list[EjecucionSalida]:
    """Entrena LightGBM y XGBoost, activa el ganador y, si salió bien, predice."""
    corridas = [_correr(db, ejecutar_entrenamiento)]
    if corridas[0].estado == "EXITO":
        corridas.append(_correr(db, ejecutar_prediccion))
    return [_ejecucion(e) for e in corridas]


@router.post("/predecir", response_model=EjecucionSalida, summary="Predecir ahora")
def predecir(db: Session = Depends(get_db), _=Depends(solo_administrador)) -> EjecucionSalida:
    """Vuelve a pronosticar con el modelo activo y recalcula ROP y sugerencias."""
    return _ejecucion(_correr(db, ejecutar_prediccion))


@router.get(
    "/productos", response_model=list[ProductoPronostico], summary="Pronóstico por producto",
)
def productos(
    db: Session = Depends(get_db), _=Depends(administrador_o_gerencia),
) -> list[ProductoPronostico]:
    """Demanda reciente frente a la prevista, ordenado por pronóstico descendente."""
    modelo_id = db.scalar(select(ModeloML.id).where(ModeloML.activo.is_(True)))
    pronostico: dict[int, float] = {}
    if modelo_id is not None:
        filas = db.execute(
            _vigentes(
                select(PrediccionDemanda.producto_id, PrediccionDemanda.demanda_predicha)
                .where(PrediccionDemanda.modelo_id == modelo_id),
                _semana_actual(),
            )
        ).all()
        for pid, valor in filas:
            pronostico[pid] = pronostico.get(pid, 0.0) + float(valor)

    historia: dict[int, list[float]] = {}
    for pid, valor in db.execute(
        select(DemandaHistorica.producto_id, DemandaHistorica.cantidad_demandada)
        .order_by(DemandaHistorica.anio, DemandaHistorica.semana_iso)
    ).all():
        historia.setdefault(pid, []).append(float(valor))

    ids = set(historia) | set(pronostico)
    nombres = {
        p.id: p for p in db.scalars(select(Producto).where(Producto.id.in_(ids))).all()
    } if ids else {}

    salida = [
        ProductoPronostico(
            producto_id=pid, codigo_sku=nombres[pid].codigo_sku, producto=nombres[pid].nombre,
            demanda_ultimas_4=round(sum(historia.get(pid, [])[-4:]), 2),
            pronostico_proximas_4=round(pronostico.get(pid, 0.0), 2),
            semanas_con_venta=sum(1 for v in historia.get(pid, []) if v > 0),
        )
        for pid in ids if pid in nombres
    ]
    return sorted(salida, key=lambda p: (-p.pronostico_proximas_4, -p.demanda_ultimas_4))


@router.get(
    "/serie/{producto_id}", response_model=SerieProducto, summary="Histórico vs pronóstico",
)
def serie(
    producto_id: int, db: Session = Depends(get_db), _=Depends(administrador_o_gerencia),
) -> SerieProducto:
    """Últimas semanas reales y las semanas pronosticadas por el modelo activo."""
    producto = obtener_o_404(db, Producto, producto_id, "el producto")
    modelo_id = db.scalar(select(ModeloML.id).where(ModeloML.activo.is_(True)))

    reales = db.execute(
        select(DemandaHistorica.anio, DemandaHistorica.semana_iso,
               DemandaHistorica.cantidad_demandada)
        .where(DemandaHistorica.producto_id == producto_id)
        .order_by(DemandaHistorica.anio.desc(), DemandaHistorica.semana_iso.desc())
        .limit(SEMANAS_SERIE)
    ).all()
    puntos: dict[tuple[int, int], dict] = {
        (a, s): {"real": float(v), "predicho": None} for a, s, v in reales
    }

    if modelo_id is not None:
        for a, s, v in db.execute(
            select(PrediccionDemanda.anio, PrediccionDemanda.semana_iso,
                   PrediccionDemanda.demanda_predicha)
            .where(PrediccionDemanda.producto_id == producto_id,
                   PrediccionDemanda.modelo_id == modelo_id)
        ).all():
            puntos.setdefault((a, s), {"real": None, "predicho": None})["predicho"] = float(v)

    return SerieProducto(
        producto_id=producto.id, codigo_sku=producto.codigo_sku, producto=producto.nombre,
        modelo_id=modelo_id,
        puntos=[
            PuntoSerie(
                anio=a, semana_iso=s, etiqueta=_etiqueta(a, s),
                inicio_semana=SemanaISO(a, s).fecha_inicio, **valores,
            )
            for (a, s), valores in sorted(puntos.items())
        ],
    )
