"""Módulo 2 — Núcleo transaccional del almacén (kardex)."""
from __future__ import annotations

import uuid as uuid_pkg
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
    true,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import DateTime

from app.models.base import PK_GRANDE, Base
from app.models.despacho import Pedido
from app.models.maestros import Lote, Producto, Ubicacion
from app.models.seguridad import Usuario

NATURALEZA_ENTRADA = "+"
NATURALEZA_SALIDA = "-"


class TipoMovimiento(Base):
    """Catálogo de tipos de movimiento. La columna `naturaleza` decide el signo."""

    __tablename__ = "tipos_movimiento"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    codigo: Mapped[str] = mapped_column(String(20), unique=True, nullable=False)
    nombre: Mapped[str] = mapped_column(String(60), nullable=False)
    naturaleza: Mapped[str] = mapped_column(String(1), nullable=False)
    afecta_costo: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    activo: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=true(), nullable=False
    )

    __table_args__ = (
        CheckConstraint("naturaleza IN ('+', '-')", name="naturaleza_valida"),
    )

    def __repr__(self) -> str:
        return f"<TipoMovimiento {self.codigo} ({self.naturaleza})>"


class MovimientoInventario(Base):
    """Kardex. Cada fila es un hecho inmutable.  RF03 · RF07."""

    __tablename__ = "movimientos_inventario"

    id: Mapped[int] = mapped_column(PK_GRANDE, primary_key=True)

    uuid_operacion: Mapped[uuid_pkg.UUID] = mapped_column(
        UUID(as_uuid=True), unique=True, nullable=False
    )

    producto_id: Mapped[int] = mapped_column(
        ForeignKey("productos.id", ondelete="RESTRICT"), nullable=False
    )
    lote_id: Mapped[int | None] = mapped_column(ForeignKey("lotes.id", ondelete="RESTRICT"))
    ubicacion_id: Mapped[int] = mapped_column(
        ForeignKey("ubicaciones.id", ondelete="RESTRICT"), nullable=False
    )
    tipo_movimiento_id: Mapped[int] = mapped_column(
        ForeignKey("tipos_movimiento.id", ondelete="RESTRICT"), nullable=False
    )
    usuario_id: Mapped[int] = mapped_column(
        ForeignKey("usuarios.id", ondelete="RESTRICT"), nullable=False
    )
    documento_venta_id: Mapped[int | None] = mapped_column(
        ForeignKey("documentos_venta.id", ondelete="SET NULL"), index=True
    )

    #: CAJAS movidas. Es la unidad en que se produce, se guarda y se vende.
    cantidad: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    #: UNIDADES sueltas movidas, de una caja ya abierta. Un movimiento lleva
    #: cajas o unidades, nunca las dos: abrir una caja son dos filas.
    unidades: Mapped[int] = mapped_column(
        Integer, default=0, server_default=text("0"), nullable=False
    )
    costo_unitario: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    saldo_posterior: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))

    # Cuándo OCURRIÓ el movimiento en el mundo real. En una venta importada es
    # la fecha de emisión del comprobante, no la de la carga: de esta columna
    # sale la serie de demanda semanal del pronóstico (app/ml/etl.py).
    fecha_movimiento: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # Cuándo se REGISTRÓ en el sistema. Coincide con la anterior salvo cuando
    # se carga algo del pasado (importación del Excel, sincronización offline);
    # ahí la diferencia entre ambas es la trazabilidad de la carga.
    registrado_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    documento_ref: Mapped[str | None] = mapped_column(String(40))
    fecha_sincronizacion: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    observacion: Mapped[str | None] = mapped_column(Text)

    producto: Mapped[Producto] = relationship(lazy="raise_on_sql")
    ubicacion: Mapped[Ubicacion] = relationship(lazy="raise_on_sql")
    tipo_movimiento: Mapped[TipoMovimiento] = relationship(lazy="raise_on_sql")
    usuario: Mapped[Usuario] = relationship(lazy="raise_on_sql")

    __table_args__ = (
        CheckConstraint(
            "cantidad >= 0 AND unidades >= 0 AND (cantidad > 0 OR unidades > 0)",
            name="cantidades_no_negativas",
        ),
        Index("ix_mov_producto_fecha", "producto_id", "fecha_movimiento"),
        Index("ix_mov_fecha", "fecha_movimiento"),
    )

    def __repr__(self) -> str:
        return f"<Movimiento {self.uuid_operacion} prod={self.producto_id} cant={self.cantidad}>"


class StockActual(Base):
    """Existencia vigente por producto, ubicación y lote.  RF04."""

    __tablename__ = "stock_actual"

    id: Mapped[int] = mapped_column(PK_GRANDE, primary_key=True)
    producto_id: Mapped[int] = mapped_column(
        ForeignKey("productos.id", ondelete="CASCADE"), nullable=False
    )
    ubicacion_id: Mapped[int] = mapped_column(
        ForeignKey("ubicaciones.id", ondelete="CASCADE"), nullable=False
    )
    lote_id: Mapped[int | None] = mapped_column(
        ForeignKey("lotes.id", ondelete="RESTRICT")
    )
    cantidad: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), default=0, server_default=text("0"), nullable=False
    )
    #: Unidades de cajas ya abiertas de este lote. Se venden sueltas.
    unidades_sueltas: Mapped[int] = mapped_column(
        Integer, default=0, server_default=text("0"), nullable=False
    )
    cantidad_reservada: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), default=0, server_default=text("0"), nullable=False
    )
    costo_promedio: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    actualizado_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    producto: Mapped[Producto] = relationship(lazy="raise_on_sql")
    ubicacion: Mapped[Ubicacion] = relationship(lazy="raise_on_sql")

    __table_args__ = (
        UniqueConstraint(
            "producto_id", "ubicacion_id", "lote_id",
            name="uq_stock_actual_producto_ubicacion_lote",
            postgresql_nulls_not_distinct=True,
        ),
        Index("ix_stock_actual_lote_id", "lote_id"),
    )

    @property
    def cantidad_disponible(self) -> Decimal:
        return self.cantidad - self.cantidad_reservada


class SyncLog(Base):
    """Bitácora de sincronización sin conexión.  RF07."""

    __tablename__ = "sync_log"

    id: Mapped[int] = mapped_column(PK_GRANDE, primary_key=True)
    uuid_operacion: Mapped[uuid_pkg.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    dispositivo_id: Mapped[int | None] = mapped_column(
        ForeignKey("dispositivos.id", ondelete="SET NULL")
    )
    encolado_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    recibido_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    estado: Mapped[str] = mapped_column(String(15), nullable=False)
    intentos: Mapped[int] = mapped_column(SmallInteger, default=1, nullable=False)
    mensaje_error: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        Index("ix_sync_uuid", "uuid_operacion"),
    )


class Alerta(Base):
    """Alertas de stock mínimo, punto de reorden, vencimiento y despachos.  RF05 · RF10 · RF11."""

    __tablename__ = "alertas"

    id: Mapped[int] = mapped_column(PK_GRANDE, primary_key=True)
    # Una alerta de stock apunta a un producto; una alerta de despacho apunta a
    # un pedido. Exactamente una de las dos referencias va llena (ver el CHECK
    # `producto_o_pedido` más abajo).
    producto_id: Mapped[int | None] = mapped_column(
        ForeignKey("productos.id", ondelete="CASCADE")
    )
    pedido_id: Mapped[int | None] = mapped_column(
        ForeignKey("pedidos.id", ondelete="CASCADE"), index=True
    )
    tipo: Mapped[str] = mapped_column(String(20), nullable=False)
    lote_id: Mapped[int | None] = mapped_column(ForeignKey("lotes.id", ondelete="CASCADE"))
    nivel: Mapped[str] = mapped_column(String(10), default="MEDIA", nullable=False)
    mensaje: Mapped[str] = mapped_column(Text, nullable=False)
    valor_referencia: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    valor_actual: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    generada_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )
    atendida_por: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id", ondelete="SET NULL"))
    atendida_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    estado: Mapped[str] = mapped_column(String(15), default="PENDIENTE", nullable=False)

    notificada_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    producto: Mapped[Producto | None] = relationship(lazy="raise_on_sql")
    pedido: Mapped[Pedido | None] = relationship(lazy="raise_on_sql")
    lote: Mapped[Lote | None] = relationship(lazy="raise_on_sql")
    atendida_por_usuario: Mapped[Usuario | None] = relationship(
        foreign_keys=[atendida_por], lazy="raise_on_sql"
    )

    __table_args__ = (
        CheckConstraint(
            "tipo IN ('MINIMO', 'ROP', 'VENCIMIENTO', "
            "'DESPACHO_PROXIMO', 'DESPACHO_VENCIDO', 'DESPACHO_REALIZADO')",
            name="tipo_valido",
        ),
        CheckConstraint("nivel IN ('ALTA', 'MEDIA', 'BAJA')", name="nivel_valido"),
        CheckConstraint(
            "estado IN ('PENDIENTE', 'ATENDIDA', 'DESCARTADA')", name="estado_valido"
        ),
        CheckConstraint(
            "producto_id IS NOT NULL OR pedido_id IS NOT NULL", name="producto_o_pedido"
        ),
        Index(
            "ix_alertas_sin_notificar",
            "generada_en",
            postgresql_where=text("notificada_en IS NULL AND estado = 'PENDIENTE'"),
        ),
    )


class DemandaHistorica(Base):
    """Serie de demanda agregada por semana ISO.  Base del RF08."""

    __tablename__ = "demanda_historica"

    id: Mapped[int] = mapped_column(PK_GRANDE, primary_key=True)
    producto_id: Mapped[int] = mapped_column(
        ForeignKey("productos.id", ondelete="CASCADE"), nullable=False
    )
    anio: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    semana_iso: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    fecha_inicio_semana: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cantidad_demandada: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=0, nullable=False)
    origen: Mapped[str] = mapped_column(String(15), default="SISTEMA", nullable=False)

    __table_args__ = (
        CheckConstraint("semana_iso BETWEEN 1 AND 53", name="semana_valida"),
        CheckConstraint(
            "origen IN ('SISTEMA', 'CARGA_INICIAL', 'SINTETICO')", name="origen_valido"
        ),
        Index("ix_demanda_prod_periodo", "producto_id", "anio", "semana_iso", unique=True),
    )
