"""Documentos de venta (boletas/facturas) y sus reportes."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, ForeignKey, Numeric, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import Date, DateTime

from app.models.base import PK_GRANDE, Base
from app.models.maestros import Almacen, Cliente


class DocumentoVenta(Base):
    __tablename__ = "documentos_venta"

    id: Mapped[int] = mapped_column(PK_GRANDE, primary_key=True)
    tipo_documento: Mapped[str] = mapped_column(String(10), nullable=False)
    serie: Mapped[str] = mapped_column(String(10), nullable=False)
    numero: Mapped[str] = mapped_column(String(20), nullable=False)
    fecha_emision: Mapped[date] = mapped_column(Date, nullable=False)
    cliente_id: Mapped[int] = mapped_column(
        ForeignKey("clientes.id", ondelete="RESTRICT"), nullable=False
    )
    almacen_id: Mapped[int] = mapped_column(
        ForeignKey("almacenes.id", ondelete="RESTRICT"), nullable=False
    )
    subtotal: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    igv: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    total: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    creado_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    #: Cuándo se anuló. Un comprobante anulado conserva sus movimientos —el
    #: kardex no se reescribe— pero deja de contar en los reportes de venta.
    anulado_en: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), index=True
    )
    motivo_anulacion: Mapped[str | None] = mapped_column(String(200))

    cliente: Mapped[Cliente] = relationship(lazy="raise_on_sql")
    almacen: Mapped[Almacen] = relationship(lazy="raise_on_sql")

    __table_args__ = (
        CheckConstraint("tipo_documento IN ('BOLETA', 'FACTURA')", name="tipo_documento_valido"),
        CheckConstraint("subtotal >= 0 AND igv >= 0 AND total >= 0", name="montos_no_negativos"),
        UniqueConstraint(
            "tipo_documento", "serie", "numero", name="uq_documentos_venta_comprobante"
        ),
    )

    def __repr__(self) -> str:
        return f"<DocumentoVenta {self.tipo_documento} {self.serie}-{self.numero}>"
