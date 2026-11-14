"""Pedidos con fecha límite y su cierre por despacho.  RF11.

Un pedido agrupa uno o más productos (`PedidoDetalle`) y se despacha completo,
sin despacho parcial por producto.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import DateTime

from app.models.base import Base
from app.models.maestros import Cliente, Producto
from app.models.seguridad import Usuario


class Pedido(Base):
    """Encargo de un cliente, con una fecha límite de entrega y uno o más productos."""

    __tablename__ = "pedidos"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    cliente_id: Mapped[int] = mapped_column(
        ForeignKey("clientes.id", ondelete="RESTRICT"), nullable=False
    )
    fecha_limite: Mapped[date] = mapped_column(Date, nullable=False)
    estado: Mapped[str] = mapped_column(String(15), default="PENDIENTE", nullable=False)
    observacion: Mapped[str | None] = mapped_column(Text)
    creado_por: Mapped[int] = mapped_column(
        ForeignKey("usuarios.id", ondelete="RESTRICT"), nullable=False
    )
    creado_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    cliente: Mapped[Cliente] = relationship(lazy="raise_on_sql")
    creado_por_usuario: Mapped[Usuario] = relationship(lazy="raise_on_sql")
    detalles: Mapped[list[PedidoDetalle]] = relationship(
        back_populates="pedido", order_by="PedidoDetalle.id", lazy="raise_on_sql"
    )
    despacho: Mapped[Despacho | None] = relationship(back_populates="pedido")

    __table_args__ = (
        CheckConstraint(
            "estado IN ('PENDIENTE', 'DESPACHADO', 'CANCELADO')", name="estado_valido"
        ),
        Index("ix_pedidos_estado_fecha_limite", "estado", "fecha_limite"),
    )

    def __repr__(self) -> str:
        return f"<Pedido {self.id} cliente={self.cliente_id} estado={self.estado}>"


class PedidoDetalle(Base):
    """Un producto y su cantidad dentro de un pedido."""

    __tablename__ = "pedido_detalles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    pedido_id: Mapped[int] = mapped_column(
        ForeignKey("pedidos.id", ondelete="CASCADE"), nullable=False
    )
    producto_id: Mapped[int] = mapped_column(
        ForeignKey("productos.id", ondelete="RESTRICT"), nullable=False
    )
    cantidad: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)

    pedido: Mapped[Pedido] = relationship(back_populates="detalles", lazy="raise_on_sql")
    producto: Mapped[Producto] = relationship(lazy="raise_on_sql")

    __table_args__ = (
        CheckConstraint("cantidad > 0", name="cantidad_positiva"),
        Index("ix_pedido_detalles_pedido_id", "pedido_id"),
        Index(
            "ix_pedido_detalles_pedido_producto", "pedido_id", "producto_id", unique=True
        ),
    )

    def __repr__(self) -> str:
        return f"<PedidoDetalle pedido={self.pedido_id} producto={self.producto_id}>"


class Despacho(Base):
    """Cierre de un pedido: registra cuándo salió realmente y si cumplió el plazo."""

    __tablename__ = "despachos"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    pedido_id: Mapped[int] = mapped_column(
        ForeignKey("pedidos.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    fecha_real: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    cumplio_plazo: Mapped[bool] = mapped_column(Boolean, nullable=False)
    observacion: Mapped[str | None] = mapped_column(Text)
    registrado_por: Mapped[int] = mapped_column(
        ForeignKey("usuarios.id", ondelete="RESTRICT"), nullable=False
    )
    registrado_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    pedido: Mapped[Pedido] = relationship(back_populates="despacho", lazy="raise_on_sql")
    registrado_por_usuario: Mapped[Usuario] = relationship(lazy="raise_on_sql")

    def __repr__(self) -> str:
        return f"<Despacho pedido={self.pedido_id} cumplio_plazo={self.cumplio_plazo}>"
