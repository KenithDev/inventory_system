"""Módulo Indicadores semanales — RF12 (EI), RF13 (RM) y RF14 (NCD)."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, Date, Index, Integer, Numeric, SmallInteger, String, func
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import DateTime

from app.models.base import Base


class IndicadorSemanal(Base):
    """Observación semanal de EI, RM y NCD, calculada por app/services/kpi.py."""

    __tablename__ = "indicadores_semanales"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    anio: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    semana_iso: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    fecha_inicio_semana: Mapped[date] = mapped_column(Date, nullable=False)
    #: Proporción de diferencia valorizada (Σ|dif| / Σsistema); menor es mejor.
    ei: Mapped[Decimal | None] = mapped_column(Numeric(12, 8))
    ncd: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    rm: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    dias_cobertura: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    fase: Mapped[str] = mapped_column(String(10), nullable=False)
    calculado_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        CheckConstraint("semana_iso BETWEEN 1 AND 53", name="semana_valida"),
        CheckConstraint("fase IN ('PREPRUEBA', 'POSPRUEBA')", name="fase_valida"),
        Index("ix_indicadores_semanales_anio_semana", "anio", "semana_iso", unique=True),
    )

    def __repr__(self) -> str:
        return f"<IndicadorSemanal {self.anio}-W{self.semana_iso:02d} fase={self.fase}>"
