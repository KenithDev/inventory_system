"""Lógica de negocio de la aprobación humana de sugerencias.  RF10."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.core.consultas import asegurar_estado, obtener_o_404
from app.models import SugerenciaReabastecimiento


def _con_relaciones(consulta):
    return consulta.options(
        joinedload(SugerenciaReabastecimiento.producto),
        joinedload(SugerenciaReabastecimiento.usuario_decision),
    )


def decidir_sugerencia(
    db: Session, *, sugerencia_id: int, decision: str, usuario_id: int
) -> SugerenciaReabastecimiento:
    """Registra la decisión humana sobre una sugerencia PENDIENTE (RF10)."""
    sugerencia = obtener_o_404(
        db, SugerenciaReabastecimiento, sugerencia_id, "la sugerencia",
        consulta=_con_relaciones(select(SugerenciaReabastecimiento)),
    )
    asegurar_estado(sugerencia, "estado", "PENDIENTE", f"La sugerencia {sugerencia_id}")

    sugerencia.estado = decision
    sugerencia.usuario_decision_id = usuario_id
    sugerencia.fecha_decision = datetime.now(timezone.utc)

    db.commit()
    return obtener_o_404(
        db, SugerenciaReabastecimiento, sugerencia_id, "la sugerencia",
        consulta=_con_relaciones(select(SugerenciaReabastecimiento)),
    )
