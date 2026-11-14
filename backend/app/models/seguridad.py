"""Módulo 1 — Seguridad y acceso.  Cubre el RF01."""
from __future__ import annotations

import uuid as uuid_pkg
from datetime import datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
    true,
)
from sqlalchemy.dialects.postgresql import INET, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import DateTime

from app.models.base import PK_GRANDE, Base


class Rol(Base):
    """Roles diferenciados exigidos por el RF01: administrador, almacén y gerencia."""

    __tablename__ = "roles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    nombre: Mapped[str] = mapped_column(String(30), unique=True, nullable=False)
    descripcion: Mapped[str | None] = mapped_column(Text)
    permisos: Mapped[dict | None] = mapped_column(
        JSONB().with_variant(JSON, "sqlite"), default=dict
    )

    usuarios: Mapped[list[Usuario]] = relationship(back_populates="rol")

    def __repr__(self) -> str:
        return f"<Rol {self.nombre}>"


class Usuario(Base):
    __tablename__ = "usuarios"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    rol_id: Mapped[int] = mapped_column(ForeignKey("roles.id", ondelete="RESTRICT"), nullable=False)
    username: Mapped[str] = mapped_column(String(50), unique=True, nullable=False, index=True)
    email: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    nombres: Mapped[str] = mapped_column(String(120), nullable=False)
    activo: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    ultimo_acceso: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    creado_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    rol: Mapped[Rol] = relationship(back_populates="usuarios")

    def __repr__(self) -> str:
        return f"<Usuario {self.username}>"


class Auditoria(Base):
    """Bitácora de cambios. Alimenta la trazabilidad exigida por la tesis."""

    __tablename__ = "auditoria"

    id: Mapped[int] = mapped_column(PK_GRANDE, primary_key=True)
    usuario_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id", ondelete="SET NULL"))
    tabla_afectada: Mapped[str] = mapped_column(String(60), nullable=False)
    accion: Mapped[str] = mapped_column(String(10), nullable=False)
    registro_id: Mapped[int | None] = mapped_column(BigInteger)
    datos_previos: Mapped[dict | None] = mapped_column(JSONB)
    ip_origen: Mapped[str | None] = mapped_column(INET)
    fecha: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )


class SuscripcionPush(Base):
    """Navegador suscrito a las notificaciones de alertas.  RF05."""

    __tablename__ = "suscripciones_push"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    usuario_id: Mapped[int] = mapped_column(
        ForeignKey("usuarios.id", ondelete="CASCADE"), nullable=False
    )
    endpoint: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    clave_p256dh: Mapped[str] = mapped_column(String(255), nullable=False)
    clave_auth: Mapped[str] = mapped_column(String(255), nullable=False)
    user_agent: Mapped[str | None] = mapped_column(Text)
    creada_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    ultimo_envio_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    activa: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=true(), nullable=False
    )

    usuario: Mapped[Usuario] = relationship(lazy="raise_on_sql")

    __table_args__ = (
        Index("ix_suscripciones_push_usuario", "usuario_id", "activa"),
    )

    def __repr__(self) -> str:
        return f"<SuscripcionPush usuario={self.usuario_id} activa={self.activa}>"


class Dispositivo(Base):
    """Dispositivos que operan la PWA. Necesario para auditar la sincronización (RF07)."""

    __tablename__ = "dispositivos"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid_dispositivo: Mapped[uuid_pkg.UUID] = mapped_column(
        UUID(as_uuid=True), unique=True, nullable=False
    )
    usuario_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id", ondelete="SET NULL"))
    modelo: Mapped[str | None] = mapped_column(String(60))
    user_agent: Mapped[str | None] = mapped_column(Text)
    ultima_sync: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
