"""Serie histórica de indicadores semanales — RF12-14."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import administrador_o_gerencia
from app.models import IndicadorSemanal

router = APIRouter(prefix="/indicadores", tags=["Indicadores"])

FASES_VALIDAS = {"PREPRUEBA", "POSPRUEBA"}


class IndicadorSemanalSalida(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    anio: int
    semana_iso: int
    fecha_inicio_semana: date
    ei: Decimal | None
    ncd: Decimal | None
    rm: Decimal | None
    dias_cobertura: Decimal | None
    fase: str
    calculado_en: datetime


class SerieIndicadores(BaseModel):
    items: list[IndicadorSemanalSalida]
    total: int


@router.get(
    "/semanales",
    response_model=SerieIndicadores,
    summary="Serie histórica de indicadores semanales (EI, RM, NCD)",
)
def listar_indicadores_semanales(
    db: Session = Depends(get_db),
    _=Depends(administrador_o_gerencia),
    desde: date | None = Query(default=None),
    hasta: date | None = Query(default=None),
    fase: str | None = Query(default=None, description="PREPRUEBA o POSPRUEBA"),
) -> SerieIndicadores:
    consulta = select(IndicadorSemanal)
    if desde is not None:
        consulta = consulta.where(IndicadorSemanal.fecha_inicio_semana >= desde)
    if hasta is not None:
        consulta = consulta.where(IndicadorSemanal.fecha_inicio_semana <= hasta)
    if fase is not None:
        consulta = consulta.where(IndicadorSemanal.fase == fase.upper())
    consulta = consulta.order_by(IndicadorSemanal.anio, IndicadorSemanal.semana_iso)

    filas = db.scalars(consulta).all()
    return SerieIndicadores(
        items=[IndicadorSemanalSalida.model_validate(f) for f in filas], total=len(filas)
    )
