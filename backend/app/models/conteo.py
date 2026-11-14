"""Módulo Conteos — conteo físico de inventario y su cierre.  RF15."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import DateTime

from app.models.base import Base
from app.models.maestros import Producto, Ubicacion
from app.models.operacion import MovimientoInventario
from app.models.seguridad import Usuario


class Conteo(Base):
    """Sesión de conteo físico sobre una ubicación."""

    __tablename__ = "conteos"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ubicacion_id: Mapped[int] = mapped_column(
        ForeignKey("ubicaciones.id", ondelete="RESTRICT"), nullable=False
    )
    estado: Mapped[str] = mapped_column(String(10), default="ABIERTO", nullable=False)
    observacion: Mapped[str | None] = mapped_column(Text)
    iniciado_por: Mapped[int] = mapped_column(
        ForeignKey("usuarios.id", ondelete="RESTRICT"), nullable=False
    )
    iniciado_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    cerrado_por: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id", ondelete="RESTRICT"))
    cerrado_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    ubicacion: Mapped[Ubicacion] = relationship(lazy="raise_on_sql")
    iniciado_por_usuario: Mapped[Usuario] = relationship(
        foreign_keys=[iniciado_por], lazy="raise_on_sql"
    )
    cerrado_por_usuario: Mapped[Usuario | None] = relationship(
        foreign_keys=[cerrado_por], lazy="raise_on_sql"
    )
    detalles: Mapped[list[ConteoDetalle]] = relationship(back_populates="conteo")

    __table_args__ = (
        CheckConstraint("estado IN ('ABIERTO', 'CERRADO')", name="estado_valido"),
    )

    def __repr__(self) -> str:
        return f"<Conteo {self.id} ubicacion={self.ubicacion_id} estado={self.estado}>"


class ConteoDetalle(Base):
    """Línea de conteo: cantidad física contada frente a la del sistema."""

    __tablename__ = "conteo_detalles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    conteo_id: Mapped[int] = mapped_column(
        ForeignKey("conteos.id", ondelete="CASCADE"), nullable=False
    )
    producto_id: Mapped[int] = mapped_column(
        ForeignKey("productos.id", ondelete="RESTRICT"), nullable=False
    )
    #: CAJAS cerradas: lo que decía el sistema, lo contado y su diferencia.
    cantidad_sistema: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    cantidad_fisica: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    diferencia: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    #: UNIDADES sueltas de cajas abiertas. Se cuentan aparte porque son otra
    #: existencia: una merma de latas sueltas no se ve mirando solo las cajas.
    unidades_sistema: Mapped[int] = mapped_column(
        Integer, server_default="0", nullable=False
    )
    unidades_fisicas: Mapped[int] = mapped_column(
        Integer, server_default="0", nullable=False
    )
    diferencia_unidades: Mapped[int] = mapped_column(
        Integer, server_default="0", nullable=False
    )
    movimiento_id: Mapped[int | None] = mapped_column(
        ForeignKey("movimientos_inventario.id", ondelete="SET NULL")
    )
    capturado_por: Mapped[int] = mapped_column(
        ForeignKey("usuarios.id", ondelete="RESTRICT"), nullable=False
    )
    capturado_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    conteo: Mapped[Conteo] = relationship(back_populates="detalles")
    producto: Mapped[Producto] = relationship(lazy="raise_on_sql")
    capturado_por_usuario: Mapped[Usuario] = relationship(lazy="raise_on_sql")
    movimiento: Mapped[MovimientoInventario | None] = relationship(lazy="raise_on_sql")

    __table_args__ = (
        UniqueConstraint("conteo_id", "producto_id"),
    )

    def __repr__(self) -> str:
        return f"<ConteoDetalle conteo={self.conteo_id} producto={self.producto_id}>"
