"""Activos fijos de la fábrica (equipos, maquinaria, vehículos)."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    func,
    text,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import DateTime

from app.models.base import Base


class Activo(Base):
    __tablename__ = "activos"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    codigo_interno: Mapped[str] = mapped_column(String(30), unique=True, nullable=False)
    nombre: Mapped[str] = mapped_column(String(140), nullable=False)
    categoria: Mapped[str] = mapped_column(String(20), nullable=False)
    marca: Mapped[str | None] = mapped_column(String(60))
    modelo: Mapped[str | None] = mapped_column(String(60))
    numero_serie: Mapped[str | None] = mapped_column(String(80), unique=True)
    anio_compra: Mapped[int | None] = mapped_column(SmallInteger)
    anio_fabricacion: Mapped[int | None] = mapped_column(SmallInteger)
    almacen_id: Mapped[int | None] = mapped_column(
        ForeignKey("almacenes.id", ondelete="SET NULL")
    )
    responsable_usuario_id: Mapped[int | None] = mapped_column(
        ForeignKey("usuarios.id", ondelete="SET NULL")
    )
    estado: Mapped[str] = mapped_column(
        String(15), default="OPERATIVO", server_default=text("'OPERATIVO'"), nullable=False
    )
    valor_compra: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    fecha_compra: Mapped[date | None] = mapped_column(Date)
    observacion: Mapped[str | None] = mapped_column(Text)
    activo: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=true(), nullable=False
    )
    creado_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        CheckConstraint(
            "categoria IN ('COMPUTO', 'MAQUINARIA', 'VEHICULO', 'OTRO')",
            name="categoria_valida",
        ),
        CheckConstraint(
            "estado IN ('OPERATIVO', 'EN_REPARACION', 'BAJA')", name="estado_valido"
        ),
    )

    def __repr__(self) -> str:
        return f"<Activo {self.codigo_interno}>"
