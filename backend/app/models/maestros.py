"""Módulo 1 — Datos maestros del negocio.  Cubre el RF02."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    Date,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import DateTime

from app.models.base import Base


class Familia(Base):
    """Familia de producto: FILETE, GRATED, TINAPA, T. SALMON, T. TOMATE, T/GRATED."""

    __tablename__ = "familias"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    codigo: Mapped[str] = mapped_column(String(20), unique=True, nullable=False)
    nombre: Mapped[str] = mapped_column(String(60), nullable=False)

    productos: Mapped[list[Producto]] = relationship(back_populates="familia")


class Especie(Base):
    """Especie o presentación asociada al producto (C, A/B, J, SARDINA, CAB., MACH…)."""

    __tablename__ = "especies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    codigo: Mapped[str] = mapped_column(String(10), unique=True, nullable=False)
    nombre: Mapped[str] = mapped_column(String(60), nullable=False)
    nombre_cientifico: Mapped[str | None] = mapped_column(String(90))

    productos: Mapped[list[Producto]] = relationship(back_populates="especie")


class UnidadMedida(Base):
    __tablename__ = "unidades_medida"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    nombre: Mapped[str] = mapped_column(String(40), unique=True, nullable=False)
    abreviatura: Mapped[str] = mapped_column(String(8), nullable=False)

    productos: Mapped[list[Producto]] = relationship(back_populates="unidad")


class Proveedor(Base):
    __tablename__ = "proveedores"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ruc: Mapped[str] = mapped_column(String(11), unique=True, nullable=False)
    razon_social: Mapped[str] = mapped_column(String(140), nullable=False)
    contacto: Mapped[str | None] = mapped_column(String(90))
    telefono: Mapped[str | None] = mapped_column(String(20))
    email: Mapped[str | None] = mapped_column(String(120))
    lead_time_promedio: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    activo: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class Cliente(Base):
    __tablename__ = "clientes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ruc: Mapped[str] = mapped_column(String(11), unique=True, nullable=False)
    razon_social: Mapped[str] = mapped_column(String(140), nullable=False)
    direccion: Mapped[str | None] = mapped_column(Text)
    canal: Mapped[str | None] = mapped_column(String(30))
    activo: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class Almacen(Base):
    __tablename__ = "almacenes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    codigo: Mapped[str] = mapped_column(String(15), unique=True, nullable=False)
    nombre: Mapped[str] = mapped_column(String(80), nullable=False)
    direccion: Mapped[str | None] = mapped_column(Text)
    tipo: Mapped[str | None] = mapped_column(String(25))

    ubicaciones: Mapped[list[Ubicacion]] = relationship(back_populates="almacen")


class Ubicacion(Base):
    """Posición física dentro del almacén. Su código QR se escanea en el RF06."""

    __tablename__ = "ubicaciones"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    almacen_id: Mapped[int] = mapped_column(
        ForeignKey("almacenes.id", ondelete="RESTRICT"), nullable=False
    )
    codigo_qr: Mapped[str] = mapped_column(String(40), unique=True, nullable=False)
    zona: Mapped[str | None] = mapped_column(String(20))
    pasillo: Mapped[str | None] = mapped_column(String(20))
    rack: Mapped[str | None] = mapped_column(String(20))
    nivel: Mapped[str | None] = mapped_column(String(20))
    capacidad_max: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))

    almacen: Mapped[Almacen] = relationship(back_populates="ubicaciones")


class Producto(Base):
    """Entidad central del modelo. Cubre el RF02."""

    __tablename__ = "productos"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    codigo_sku: Mapped[str] = mapped_column(String(30), unique=True, nullable=False, index=True)
    codigo_barras: Mapped[str | None] = mapped_column(String(50), unique=True, index=True)
    nombre: Mapped[str] = mapped_column(String(140), nullable=False)

    marca: Mapped[str | None] = mapped_column(String(60), index=True)

    familia_id: Mapped[int] = mapped_column(
        ForeignKey("familias.id", ondelete="RESTRICT"), nullable=False
    )
    especie_id: Mapped[int] = mapped_column(
        ForeignKey("especies.id", ondelete="RESTRICT"), nullable=False
    )
    unidad_id: Mapped[int] = mapped_column(
        ForeignKey("unidades_medida.id", ondelete="RESTRICT"), nullable=False
    )

    presentacion: Mapped[str | None] = mapped_column(String(40))
    stock_minimo: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=0, nullable=False)

    stock_maximo: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))

    lead_time_dias: Mapped[int | None] = mapped_column(Integer)
    nivel_servicio: Mapped[Decimal] = mapped_column(Numeric(4, 3), default=Decimal("0.950"))

    costo_unitario: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    precio_venta: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))

    precio_por_caja: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    precio_por_unidad: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    unidades_por_caja: Mapped[int | None] = mapped_column(Integer)

    requiere_lote: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=true(), nullable=False
    )

    activo: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    creado_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    familia: Mapped[Familia] = relationship(back_populates="productos")
    especie: Mapped[Especie] = relationship(back_populates="productos")
    unidad: Mapped[UnidadMedida] = relationship(back_populates="productos")
    lotes: Mapped[list[Lote]] = relationship(back_populates="producto")

    __table_args__ = ()

    def __repr__(self) -> str:
        return f"<Producto {self.codigo_sku}>"


class Lote(Base):
    """Lote de producción. Relevante para conservas por la fecha de vencimiento."""

    __tablename__ = "lotes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    producto_id: Mapped[int] = mapped_column(
        ForeignKey("productos.id", ondelete="RESTRICT"), nullable=False
    )
    codigo_lote: Mapped[str] = mapped_column(String(30), nullable=False)
    fecha_produccion: Mapped[date | None] = mapped_column(Date)
    fecha_vencimiento: Mapped[date | None] = mapped_column(Date, index=True)
    cantidad_inicial: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=0, nullable=False)
    #: Agrupa los lotes de una misma corrida de producción (PROD-AAAAMMDD-###).
    #: Cada producto conserva su propio lote porque cada uno vence distinto;
    #: esta referencia solo dice que salieron de la misma jornada.
    referencia_produccion: Mapped[str | None] = mapped_column(String(40), index=True)

    producto: Mapped[Producto] = relationship(back_populates="lotes")

    __table_args__ = (
        UniqueConstraint("producto_id", "codigo_lote", name="uq_lotes_producto_codigo"),
        Index("ix_lotes_producto_fecha_vencimiento", "producto_id", "fecha_vencimiento"),
    )
