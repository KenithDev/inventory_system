"""Sugerencias de reabastecimiento y su aprobación humana.  RF09 · RF10."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.core.config import settings
from app.core.database import get_db
from app.core.deps import administrador_o_gerencia, solo_administrador
from app.models import SugerenciaReabastecimiento, Usuario
from app.services.reabastecimiento import decidir_sugerencia

router = APIRouter(prefix="/reabastecimiento", tags=["Reabastecimiento"])

ESTADOS_VALIDOS = {"PENDIENTE", "APROBADA", "RECHAZADA"}
DECISIONES_VALIDAS = {"APROBADA", "RECHAZADA"}


class SugerenciaSalida(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    producto_id: int
    codigo_sku: str
    producto: str
    cantidad_sugerida: float
    stock_actual_momento: float
    punto_reorden_momento: float
    demanda_predicha_momento: float | None
    fecha_propuesta: date | None
    estado: str
    fecha_generacion: datetime
    usuario_decision_id: int | None
    usuario_decision_nombre: str | None
    fecha_decision: datetime | None
    semana: date
    es_nueva: bool | None
    algoritmo: str | None
    mase: float | None
    semanas_entrenamiento: int | None


class DecisionSugerencia(BaseModel):
    decision: str = Field(description="APROBADA o RECHAZADA")


def _con_relaciones(consulta):
    return consulta.options(
        joinedload(SugerenciaReabastecimiento.producto),
        joinedload(SugerenciaReabastecimiento.usuario_decision),
    )


def _semana(s: SugerenciaReabastecimiento) -> date:
    """Lunes de la semana a la que corresponde la sugerencia."""
    if s.fecha_corte is not None:
        return s.fecha_corte
    dia = s.fecha_generacion.astimezone(ZoneInfo(settings.tz)).date()
    return dia - timedelta(days=dia.weekday())


def _a_salida(s: SugerenciaReabastecimiento) -> SugerenciaSalida:
    return SugerenciaSalida(
        id=s.id,
        producto_id=s.producto_id,
        codigo_sku=s.producto.codigo_sku if s.producto else "",
        producto=s.producto.nombre if s.producto else "",
        cantidad_sugerida=s.cantidad_sugerida,
        stock_actual_momento=s.stock_actual_momento,
        punto_reorden_momento=s.punto_reorden_momento,
        demanda_predicha_momento=s.demanda_predicha_momento,
        fecha_propuesta=s.fecha_propuesta,
        estado=s.estado,
        fecha_generacion=s.fecha_generacion,
        usuario_decision_id=s.usuario_decision_id,
        usuario_decision_nombre=s.usuario_decision.nombres if s.usuario_decision else None,
        fecha_decision=s.fecha_decision,
        semana=_semana(s),
        es_nueva=s.es_nueva,
        algoritmo=s.algoritmo,
        mase=s.mase,
        semanas_entrenamiento=s.semanas_entrenamiento,
    )


@router.get("/sugerencias", response_model=list[SugerenciaSalida], summary="Consultar sugerencias")
def listar_sugerencias(
    db: Session = Depends(get_db),
    _=Depends(administrador_o_gerencia),
    estado: str = "PENDIENTE",
) -> list[SugerenciaSalida]:
    """Sugerencias de la semana más reciente a la más antigua; en cada semana, por PRIORIDAD."""
    if estado.upper() not in ESTADOS_VALIDOS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Estado inválido. Debe ser uno de: {', '.join(sorted(ESTADOS_VALIDOS))}.",
        )

    deficit = (
        SugerenciaReabastecimiento.punto_reorden_momento
        - SugerenciaReabastecimiento.stock_actual_momento
    )
    filas = db.scalars(
        _con_relaciones(select(SugerenciaReabastecimiento))
        .where(SugerenciaReabastecimiento.estado == estado.upper())
        .order_by(deficit.desc(), SugerenciaReabastecimiento.fecha_generacion.desc())
    ).all()

    # El orden es estable: dentro de cada semana se conserva la prioridad de la consulta.
    return sorted((_a_salida(s) for s in filas), key=lambda s: s.semana, reverse=True)


@router.patch(
    "/sugerencias/{sugerencia_id}", response_model=SugerenciaSalida, summary="Aprobar o rechazar",
)
def decidir(
    sugerencia_id: int,
    datos: DecisionSugerencia,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(solo_administrador),
) -> SugerenciaSalida:
    """Registra la decisión humana sobre una sugerencia PENDIENTE (RF10)."""
    decision = datos.decision.upper()
    if decision not in DECISIONES_VALIDAS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Decisión inválida. Debe ser una de: {', '.join(sorted(DECISIONES_VALIDAS))}.",
        )

    sugerencia = decidir_sugerencia(
        db, sugerencia_id=sugerencia_id, decision=decision, usuario_id=usuario.id
    )
    return _a_salida(sugerencia)
