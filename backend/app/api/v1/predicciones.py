"""Consulta de predicciones de demanda.  RF08."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.core.config import settings
from app.core.consultas import obtener_o_404
from app.core.database import get_db
from app.core.deps import administrador_o_gerencia
from app.core.semanas import semana_iso_de
from app.models import ModeloML, PrediccionDemanda, Producto

router = APIRouter(prefix="/predicciones", tags=["Predicciones"])


class PrediccionSalida(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    producto_id: int
    codigo_sku: str
    producto: str
    modelo_id: int
    anio: int
    semana_iso: int
    demanda_predicha: float
    fecha_generacion: datetime


def _con_relaciones(consulta):
    return consulta.options(joinedload(PrediccionDemanda.producto))


def _a_salida(p: PrediccionDemanda) -> PrediccionSalida:
    return PrediccionSalida(
        id=p.id,
        producto_id=p.producto_id,
        codigo_sku=p.producto.codigo_sku if p.producto else "",
        producto=p.producto.nombre if p.producto else "",
        modelo_id=p.modelo_id,
        anio=p.anio,
        semana_iso=p.semana_iso,
        demanda_predicha=p.demanda_predicha,
        fecha_generacion=p.fecha_generacion,
    )


class ResumenPredicciones(BaseModel):
    anio: int | None
    semana_iso: int | None
    total_demanda_predicha: float
    productos_con_prediccion: int
    generado_en: datetime | None
    items: list[PrediccionSalida]


# Va ANTES de `/{producto_id}`: si no, "proximas" se intenta leer como un id
# y el frontend recibía un 422.
@router.get("/proximas", response_model=ResumenPredicciones, summary="Próxima semana")
def proximas(
    limite: int = 8, db: Session = Depends(get_db), _=Depends(administrador_o_gerencia),
) -> ResumenPredicciones:
    """La semana futura más próxima del modelo activo, de mayor a menor demanda."""
    semana = semana_iso_de(datetime.now(ZoneInfo(settings.tz)).date())
    modelo_id = db.scalar(select(ModeloML.id).where(ModeloML.activo.is_(True)))
    vacio = ResumenPredicciones(
        anio=None, semana_iso=None, total_demanda_predicha=0, productos_con_prediccion=0,
        generado_en=None, items=[],
    )
    if modelo_id is None:
        return vacio

    primera = db.execute(
        select(PrediccionDemanda.anio, PrediccionDemanda.semana_iso)
        .where(
            PrediccionDemanda.modelo_id == modelo_id,
            (PrediccionDemanda.anio > semana.anio)
            | (
                (PrediccionDemanda.anio == semana.anio)
                & (PrediccionDemanda.semana_iso >= semana.semana)
            ),
        )
        .order_by(PrediccionDemanda.anio, PrediccionDemanda.semana_iso)
        .limit(1)
    ).first()
    if primera is None:
        return vacio

    filas = db.scalars(
        _con_relaciones(select(PrediccionDemanda))
        .where(
            PrediccionDemanda.modelo_id == modelo_id,
            PrediccionDemanda.anio == primera.anio,
            PrediccionDemanda.semana_iso == primera.semana_iso,
        )
        .order_by(PrediccionDemanda.demanda_predicha.desc())
    ).all()
    return ResumenPredicciones(
        anio=primera.anio,
        semana_iso=primera.semana_iso,
        total_demanda_predicha=round(sum(float(p.demanda_predicha) for p in filas), 2),
        productos_con_prediccion=len(filas),
        generado_en=max(p.fecha_generacion for p in filas),
        items=[_a_salida(p) for p in filas[: max(1, limite)]],
    )


@router.get(
    "/{producto_id}", response_model=list[PrediccionSalida], summary="Predicciones de un producto",
)
def obtener_predicciones(
    producto_id: int, db: Session = Depends(get_db), _=Depends(administrador_o_gerencia),
) -> list[PrediccionSalida]:
    """Predicciones vigentes de un producto, de la semana más próxima a la más lejana."""
    obtener_o_404(db, Producto, producto_id, "el producto")

    filas = db.scalars(
        _con_relaciones(select(PrediccionDemanda))
        .where(PrediccionDemanda.producto_id == producto_id)
        .order_by(PrediccionDemanda.anio, PrediccionDemanda.semana_iso)
    ).all()

    return [_a_salida(p) for p in filas]
