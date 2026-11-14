from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import Date, DateTime

from app.models.base import PK_GRANDE, Base
from app.models.maestros import Especie, Familia, Producto
from app.models.seguridad import Usuario


class FeatureDemanda(Base):
    """Fila de features (lags, medias móviles) lista para entrenar o predecir."""

    __tablename__ = "features_demanda"

    id: Mapped[int] = mapped_column(PK_GRANDE, primary_key=True)
    producto_id: Mapped[int] = mapped_column(
        ForeignKey("productos.id", ondelete="CASCADE"), nullable=False
    )
    anio: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    semana_iso: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    familia_id: Mapped[int | None] = mapped_column(
        ForeignKey("familias.id", ondelete="SET NULL")
    )
    especie_id: Mapped[int | None] = mapped_column(
        ForeignKey("especies.id", ondelete="SET NULL")
    )
    lag_1: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    lag_2: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    lag_4: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    lag_8: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    media_movil_4: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    media_movil_8: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    semanas_desde_ultima_venta: Mapped[Decimal | None] = mapped_column(Numeric(6, 1))
    mes: Mapped[int | None] = mapped_column(SmallInteger)
    trimestre: Mapped[int | None] = mapped_column(SmallInteger)
    semana_del_anio: Mapped[int | None] = mapped_column(SmallInteger)
    cantidad_producida: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    target: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    creado_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    producto: Mapped[Producto] = relationship(lazy="raise_on_sql")
    familia: Mapped[Familia | None] = relationship(lazy="raise_on_sql")
    especie: Mapped[Especie | None] = relationship(lazy="raise_on_sql")

    __table_args__ = (
        CheckConstraint("semana_iso BETWEEN 1 AND 53", name="semana_valida"),
        UniqueConstraint("producto_id", "anio", "semana_iso"),
    )


class ModeloML(Base):
    """Un modelo entrenado. Como mucho uno tiene `activo=true` a la vez."""

    __tablename__ = "modelos_ml"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    nombre: Mapped[str] = mapped_column(String(60), nullable=False)
    algoritmo: Mapped[str] = mapped_column(String(20), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    ruta_artefacto: Mapped[str | None] = mapped_column(String(255))
    mae: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    rmse: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    r2: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    mase: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    hiperparametros: Mapped[dict | None] = mapped_column(JSON)
    semanas_entrenamiento: Mapped[int | None] = mapped_column(Integer)
    fecha_entrenamiento: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    activo: Mapped[bool] = mapped_column(Boolean, server_default=text("false"), nullable=False)

    __table_args__ = (
        CheckConstraint(
            "algoritmo IN ('lightgbm', 'xgboost', 'croston', 'media_movil', 'naive')",
            name="algoritmo_valido",
        ),
        Index(
            "ux_modelos_ml_activo", "activo", unique=True,
            postgresql_where=text("activo = true"),
        ),
    )

    def __repr__(self) -> str:
        return f"<ModeloML {self.nombre} v{self.version} ({self.algoritmo})>"


class PrediccionDemanda(Base):
    """Demanda semanal predicha por un modelo, para una ventana futura."""

    __tablename__ = "predicciones_demanda"

    id: Mapped[int] = mapped_column(PK_GRANDE, primary_key=True)
    producto_id: Mapped[int] = mapped_column(
        ForeignKey("productos.id", ondelete="CASCADE"), nullable=False
    )
    modelo_id: Mapped[int] = mapped_column(
        ForeignKey("modelos_ml.id", ondelete="RESTRICT"), nullable=False
    )
    anio: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    semana_iso: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    demanda_predicha: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    fecha_generacion: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    producto: Mapped[Producto] = relationship(lazy="raise_on_sql")
    modelo: Mapped[ModeloML] = relationship(lazy="raise_on_sql")

    __table_args__ = (
        CheckConstraint("semana_iso BETWEEN 1 AND 53", name="semana_valida"),
        UniqueConstraint("producto_id", "anio", "semana_iso", "modelo_id"),
    )


class ParametroROP(Base):
    """Punto de reorden vigente de un producto.  RF09."""

    __tablename__ = "parametros_rop"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    producto_id: Mapped[int] = mapped_column(
        ForeignKey("productos.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    demanda_diaria_estimada: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    desviacion_estandar_demanda: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    lead_time_dias: Mapped[int | None] = mapped_column(Integer)
    nivel_servicio: Mapped[Decimal] = mapped_column(
        Numeric(4, 3), server_default=text("0.95"), nullable=False
    )
    z_valor: Mapped[Decimal] = mapped_column(
        Numeric(4, 3), server_default=text("1.65"), nullable=False
    )
    stock_seguridad: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    punto_reorden: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))

    origen_lead_time: Mapped[str | None] = mapped_column(String(15))
    dispersion_lead_time: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))

    nivel_objetivo: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))

    fecha_calculo: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        CheckConstraint(
            "origen_lead_time IN ('INFERIDO', 'HEREDADO', 'DEFECTO', 'MANUAL')",
            name="origen_lead_time_valido",
        ),
    )

    producto: Mapped[Producto] = relationship(lazy="raise_on_sql")


class SugerenciaReabastecimiento(Base):
    """Sugerencia de reabastecimiento, pendiente de aprobación humana.  RF10."""

    __tablename__ = "sugerencias_reabastecimiento"

    id: Mapped[int] = mapped_column(PK_GRANDE, primary_key=True)
    producto_id: Mapped[int] = mapped_column(
        ForeignKey("productos.id", ondelete="CASCADE"), nullable=False
    )
    cantidad_sugerida: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    stock_actual_momento: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    punto_reorden_momento: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    demanda_predicha_momento: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    fecha_propuesta: Mapped[date | None] = mapped_column(Date)
    estado: Mapped[str] = mapped_column(
        String(15), server_default=text("'PENDIENTE'"), nullable=False
    )
    fecha_generacion: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    usuario_decision_id: Mapped[int | None] = mapped_column(
        ForeignKey("usuarios.id", ondelete="SET NULL")
    )
    fecha_decision: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Solo en las del recálculo histórico (app/ml/recalculo_historico.py); NULL en las del job.
    fecha_corte: Mapped[date | None] = mapped_column(Date)
    es_nueva: Mapped[bool | None] = mapped_column(Boolean)
    algoritmo: Mapped[str | None] = mapped_column(String(20))
    mase: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    semanas_entrenamiento: Mapped[int | None] = mapped_column(Integer)

    producto: Mapped[Producto] = relationship(lazy="raise_on_sql")
    usuario_decision: Mapped[Usuario | None] = relationship(lazy="raise_on_sql")

    __table_args__ = (
        CheckConstraint("estado IN ('PENDIENTE', 'APROBADA', 'RECHAZADA')", name="estado_valido"),
        Index(
            "ix_sugerencias_reabastecimiento_producto_id_estado", "producto_id", "estado",
        ),
    )


class EjecucionML(Base):
    """Una corrida del pipeline ML (entrenamiento o predicción), nodo por nodo.

    Sin este registro un entrenamiento fallido en el scheduler solo dejaba un
    traceback en los logs del contenedor: desde la aplicación no había forma de
    saber si el modelo nunca se entrenó, si falló o en qué paso.
    """

    __tablename__ = "ejecuciones_ml"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    pipeline: Mapped[str] = mapped_column(String(20), nullable=False)
    origen: Mapped[str] = mapped_column(String(20), nullable=False)
    estado: Mapped[str] = mapped_column(String(20), nullable=False)
    #: Un elemento por nodo: nombre, estado, duración, resumen y error.
    nodos: Mapped[list | None] = mapped_column(JSON)
    error: Mapped[str | None] = mapped_column(String(2000))
    modelo_id: Mapped[int | None] = mapped_column(
        ForeignKey("modelos_ml.id", ondelete="SET NULL")
    )
    fecha_inicio: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    fecha_fin: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("pipeline IN ('ENTRENAMIENTO', 'PREDICCION')", name="pipeline_valido"),
        CheckConstraint("origen IN ('SCHEDULER', 'MANUAL', 'ARRANQUE')", name="origen_valido"),
        CheckConstraint(
            "estado IN ('EN_CURSO', 'EXITO', 'OMITIDO', 'ERROR')", name="estado_valido",
        ),
        Index("ix_ejecuciones_ml_pipeline_fecha_inicio", "pipeline", "fecha_inicio"),
    )
