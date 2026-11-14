"""Esquema completo de la base: consolida las migraciones 0001 a 0029.

Crea desde cero exactamente la estructura que dejaba aplicar en orden las 29
migraciones anteriores: tablas, índices, restricciones, la función y los
triggers del kardex, Row Level Security y los catálogos semilla.

Conserva a propósito el id de revisión "0029": una base que ya estaba en 0029
(producción) la da por aplicada y `alembic upgrade head` no hace nada; una base
vacía la aplica entera y queda en 0029. La siguiente migración es la 0030, con
down_revision = "0029".

Las 29 migraciones originales, con sus notas de diseño (p. ej. la de la 0006
que cita el cuerpo de fn_actualizar_stock), siguen en el historial de git.

Revision ID: 0029
Revises:
Create Date: 2026-11-13
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0029'
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# --- Kardex: stock_actual se mantiene por trigger y el kardex es append-only ---

FN_ACTUALIZAR_STOCK = r"""
CREATE FUNCTION public.fn_actualizar_stock() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE
    v_signo         SMALLINT;
    v_cajas         NUMERIC(12,2);
    v_unidades      INTEGER;
    v_minimo        NUMERIC(12,2);
    v_sku           VARCHAR(30);
    v_requiere_lote BOOLEAN;
BEGIN
    SELECT requiere_lote INTO v_requiere_lote FROM productos WHERE id = NEW.producto_id;
    IF v_requiere_lote AND NEW.lote_id IS NULL THEN
        RAISE EXCEPTION
            'El producto id % exige lote_id en cada movimiento.', NEW.producto_id
            USING ERRCODE = 'not_null_violation';
    END IF;

    SELECT CASE WHEN naturaleza = '+' THEN 1 ELSE -1 END
      INTO v_signo
      FROM tipos_movimiento
     WHERE id = NEW.tipo_movimiento_id;

    INSERT INTO stock_actual (producto_id, ubicacion_id, lote_id, cantidad,
                              unidades_sueltas, cantidad_reservada,
                              costo_promedio, actualizado_en)
    VALUES (NEW.producto_id, NEW.ubicacion_id, NEW.lote_id,
            v_signo * NEW.cantidad, v_signo * NEW.unidades,
            0, NEW.costo_unitario, now())
    ON CONFLICT (producto_id, ubicacion_id, lote_id) DO UPDATE
        SET cantidad         = stock_actual.cantidad + v_signo * NEW.cantidad,
            unidades_sueltas = stock_actual.unidades_sueltas + v_signo * NEW.unidades,
            costo_promedio   = COALESCE(EXCLUDED.costo_promedio, stock_actual.costo_promedio),
            actualizado_en   = now()
    RETURNING cantidad, unidades_sueltas INTO v_cajas, v_unidades;

    -- Ninguna de las dos existencias puede quedar negativa. Se valida sobre
    -- el saldo ya resuelto por el UPSERT, no sobre el valor especulativo del
    -- INSERT (ver la nota de la migracion 0006).
    IF v_cajas < 0 THEN
        RAISE EXCEPTION
            'Stock insuficiente: no hay % cajas del producto id % en la ubicacion id %.',
            NEW.cantidad, NEW.producto_id, NEW.ubicacion_id
            USING ERRCODE = 'check_violation';
    END IF;

    IF v_unidades < 0 THEN
        RAISE EXCEPTION
            'No hay % unidades sueltas del producto id %: abre una caja primero.',
            NEW.unidades, NEW.producto_id
            USING ERRCODE = 'check_violation';
    END IF;

    UPDATE movimientos_inventario
       SET saldo_posterior = v_cajas
     WHERE id = NEW.id;

    -- RF05: alerta de stock minimo, sobre el total de CAJAS del producto.
    SELECT p.stock_minimo, p.codigo_sku
      INTO v_minimo, v_sku
      FROM productos p
     WHERE p.id = NEW.producto_id;

    IF v_minimo IS NOT NULL AND v_minimo > 0 THEN
        SELECT COALESCE(SUM(cantidad), 0) INTO v_cajas
          FROM stock_actual
         WHERE producto_id = NEW.producto_id;

        IF v_cajas < v_minimo THEN
            IF NOT EXISTS (
                SELECT 1 FROM alertas
                 WHERE producto_id = NEW.producto_id
                   AND tipo = 'MINIMO'
                   AND estado = 'PENDIENTE'
            ) THEN
                INSERT INTO alertas (producto_id, tipo, nivel, mensaje,
                                     valor_referencia, valor_actual, estado)
                VALUES (NEW.producto_id, 'MINIMO', 'ALTA',
                        'El stock del producto ' || v_sku ||
                        ' cayo por debajo del minimo establecido.',
                        v_minimo, v_cajas, 'PENDIENTE');
            END IF;
        END IF;
    END IF;

    RETURN NEW;
END;
$$;
"""

FN_KARDEX_INMUTABLE = r"""
CREATE FUNCTION public.fn_kardex_inmutable() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    RAISE EXCEPTION
        'El kardex es inmutable (append-only). Registre un movimiento de ajuste '
        'en lugar de modificar o eliminar el movimiento %.', OLD.id;
END;
$$;
"""

TRIGGERS = (
    "CREATE TRIGGER trg_actualizar_stock AFTER INSERT ON public.movimientos_inventario FOR EACH ROW EXECUTE FUNCTION public.fn_actualizar_stock();",
    "CREATE TRIGGER trg_kardex_no_delete BEFORE DELETE ON public.movimientos_inventario FOR EACH ROW EXECUTE FUNCTION public.fn_kardex_inmutable();",
    "CREATE TRIGGER trg_kardex_no_update BEFORE UPDATE OF producto_id, ubicacion_id, tipo_movimiento_id, cantidad, uuid_operacion ON public.movimientos_inventario FOR EACH ROW EXECUTE FUNCTION public.fn_kardex_inmutable();",
)

# --- Row Level Security: las mismas tablas que tenían RLS al llegar a 0029 ---

TABLAS_CON_RLS = (
    "alembic_version",
    "alertas",
    "almacenes",
    "auditoria",
    "clientes",
    "demanda_historica",
    "dispositivos",
    "especies",
    "familias",
    "lotes",
    "movimientos_inventario",
    "productos",
    "proveedores",
    "roles",
    "suscripciones_push",
    "sync_log",
    "tipos_movimiento",
    "ubicaciones",
    "unidades_medida",
    "usuarios",
)

# --- Catálogos semilla (los ids quedan 1..n, igual que en la cadena vieja) ---

SEMILLAS = (
    "INSERT INTO especies (codigo, nombre) VALUES "
    "('ANCH', 'Anchoveta'), ('LOR', 'Lorna'), ('PEJ', 'Pejerrey'), "
    "('PESC', 'Pescado (sin especificar)')",
    "INSERT INTO familias (codigo, nombre) VALUES ('TPN', 'TINAPON'), ('ENT', 'ENTERO')",
    "INSERT INTO tipos_movimiento (codigo, nombre, naturaleza, afecta_costo, activo) VALUES "
    "('SAL_APERTURA', 'Caja abierta para vender suelto', '-', false, true), "
    "('ENT_APERTURA', 'Unidades de una caja abierta', '+', false, true)",
)


def upgrade() -> None:
    op.create_table('almacenes',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('codigo', sa.String(length=15), nullable=False),
    sa.Column('nombre', sa.String(length=80), nullable=False),
    sa.Column('direccion', sa.Text(), nullable=True),
    sa.Column('tipo', sa.String(length=25), nullable=True),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_almacenes')),
    sa.UniqueConstraint('codigo', name=op.f('uq_almacenes_codigo'))
    )
    op.create_table('clientes',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('ruc', sa.String(length=11), nullable=False),
    sa.Column('razon_social', sa.String(length=140), nullable=False),
    sa.Column('direccion', sa.Text(), nullable=True),
    sa.Column('canal', sa.String(length=30), nullable=True),
    sa.Column('activo', sa.Boolean(), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_clientes')),
    sa.UniqueConstraint('ruc', name=op.f('uq_clientes_ruc'))
    )
    op.create_table('especies',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('codigo', sa.String(length=10), nullable=False),
    sa.Column('nombre', sa.String(length=60), nullable=False),
    sa.Column('nombre_cientifico', sa.String(length=90), nullable=True),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_especies')),
    sa.UniqueConstraint('codigo', name=op.f('uq_especies_codigo'))
    )
    op.create_table('familias',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('codigo', sa.String(length=20), nullable=False),
    sa.Column('nombre', sa.String(length=60), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_familias')),
    sa.UniqueConstraint('codigo', name=op.f('uq_familias_codigo'))
    )
    op.create_table('indicadores_semanales',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('anio', sa.SmallInteger(), nullable=False),
    sa.Column('semana_iso', sa.SmallInteger(), nullable=False),
    sa.Column('fecha_inicio_semana', sa.Date(), nullable=False),
    sa.Column('ei', sa.Numeric(precision=10, scale=4), nullable=True),
    sa.Column('ncd', sa.Numeric(precision=10, scale=4), nullable=True),
    sa.Column('fase', sa.String(length=10), nullable=False),
    sa.Column('calculado_en', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('rm', sa.Numeric(precision=10, scale=4), nullable=True),
    sa.Column('dias_cobertura', sa.Numeric(precision=10, scale=2), nullable=True),
    sa.CheckConstraint("fase IN ('PREPRUEBA', 'POSPRUEBA')", name=op.f('ck_indicadores_semanales_ck_indicadores_semanales_fase_valida')),
    sa.CheckConstraint('semana_iso BETWEEN 1 AND 53', name=op.f('ck_indicadores_semanales_ck_indicadores_semanales_semana_valida')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_indicadores_semanales'))
    )
    op.create_index('ix_indicadores_semanales_anio_semana', 'indicadores_semanales', ['anio', 'semana_iso'], unique=True)
    op.create_table('modelos_ml',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('nombre', sa.String(length=60), nullable=False),
    sa.Column('algoritmo', sa.String(length=20), nullable=False),
    sa.Column('version', sa.Integer(), nullable=False),
    sa.Column('ruta_artefacto', sa.String(length=255), nullable=True),
    sa.Column('mae', sa.Numeric(precision=10, scale=4), nullable=True),
    sa.Column('rmse', sa.Numeric(precision=10, scale=4), nullable=True),
    sa.Column('r2', sa.Numeric(precision=10, scale=4), nullable=True),
    sa.Column('mase', sa.Numeric(precision=10, scale=4), nullable=True),
    sa.Column('hiperparametros', sa.JSON(), nullable=True),
    sa.Column('semanas_entrenamiento', sa.Integer(), nullable=True),
    sa.Column('fecha_entrenamiento', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('activo', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.CheckConstraint("algoritmo IN ('lightgbm', 'xgboost', 'croston', 'media_movil', 'naive')", name=op.f('ck_modelos_ml_algoritmo_valido')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_modelos_ml'))
    )
    op.create_index('ux_modelos_ml_activo', 'modelos_ml', ['activo'], unique=True, postgresql_where=sa.text('activo = true'))
    op.create_table('proveedores',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('ruc', sa.String(length=11), nullable=False),
    sa.Column('razon_social', sa.String(length=140), nullable=False),
    sa.Column('contacto', sa.String(length=90), nullable=True),
    sa.Column('telefono', sa.String(length=20), nullable=True),
    sa.Column('email', sa.String(length=120), nullable=True),
    sa.Column('lead_time_promedio', sa.Numeric(precision=5, scale=2), nullable=True),
    sa.Column('activo', sa.Boolean(), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_proveedores')),
    sa.UniqueConstraint('ruc', name=op.f('uq_proveedores_ruc'))
    )
    op.create_table('roles',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('nombre', sa.String(length=30), nullable=False),
    sa.Column('descripcion', sa.Text(), nullable=True),
    sa.Column('permisos', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_roles')),
    sa.UniqueConstraint('nombre', name=op.f('uq_roles_nombre'))
    )
    op.create_table('tipos_movimiento',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('codigo', sa.String(length=20), nullable=False),
    sa.Column('nombre', sa.String(length=60), nullable=False),
    sa.Column('naturaleza', sa.String(length=1), nullable=False),
    sa.Column('afecta_costo', sa.Boolean(), nullable=False),
    sa.Column('activo', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.CheckConstraint("naturaleza IN ('+', '-')", name=op.f('ck_tipos_movimiento_ck_tipos_movimiento_naturaleza_valida')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_tipos_movimiento')),
    sa.UniqueConstraint('codigo', name=op.f('uq_tipos_movimiento_codigo'))
    )
    op.create_table('unidades_medida',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('nombre', sa.String(length=40), nullable=False),
    sa.Column('abreviatura', sa.String(length=8), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_unidades_medida')),
    sa.UniqueConstraint('nombre', name=op.f('uq_unidades_medida_nombre'))
    )
    op.create_table('documentos_venta',
    sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), nullable=False),
    sa.Column('tipo_documento', sa.String(length=10), nullable=False),
    sa.Column('serie', sa.String(length=10), nullable=False),
    sa.Column('numero', sa.String(length=20), nullable=False),
    sa.Column('fecha_emision', sa.Date(), nullable=False),
    sa.Column('cliente_id', sa.Integer(), nullable=False),
    sa.Column('almacen_id', sa.Integer(), nullable=False),
    sa.Column('subtotal', sa.Numeric(precision=12, scale=2), nullable=False),
    sa.Column('igv', sa.Numeric(precision=12, scale=2), nullable=False),
    sa.Column('total', sa.Numeric(precision=12, scale=2), nullable=False),
    sa.Column('creado_en', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('anulado_en', sa.DateTime(timezone=True), nullable=True),
    sa.Column('motivo_anulacion', sa.String(length=200), nullable=True),
    sa.CheckConstraint("tipo_documento IN ('BOLETA', 'FACTURA')", name=op.f('ck_documentos_venta_ck_documentos_venta_tipo_documento_valido')),
    sa.CheckConstraint('subtotal >= 0 AND igv >= 0 AND total >= 0', name=op.f('ck_documentos_venta_ck_documentos_venta_montos_no_negativos')),
    sa.ForeignKeyConstraint(['almacen_id'], ['almacenes.id'], name=op.f('fk_documentos_venta_almacen_id'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['cliente_id'], ['clientes.id'], name=op.f('fk_documentos_venta_cliente_id'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_documentos_venta')),
    sa.UniqueConstraint('tipo_documento', 'serie', 'numero', name='uq_documentos_venta_comprobante')
    )
    op.create_index(op.f('ix_documentos_venta_anulado_en'), 'documentos_venta', ['anulado_en'], unique=False)
    op.create_table('ejecuciones_ml',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('pipeline', sa.String(length=20), nullable=False),
    sa.Column('origen', sa.String(length=20), nullable=False),
    sa.Column('estado', sa.String(length=20), nullable=False),
    sa.Column('nodos', sa.JSON(), nullable=True),
    sa.Column('error', sa.String(length=2000), nullable=True),
    sa.Column('modelo_id', sa.Integer(), nullable=True),
    sa.Column('fecha_inicio', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('fecha_fin', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("estado IN ('EN_CURSO', 'EXITO', 'OMITIDO', 'ERROR')", name=op.f('ck_ejecuciones_ml_ck_ejecuciones_ml_estado_valido')),
    sa.CheckConstraint("origen IN ('SCHEDULER', 'MANUAL', 'ARRANQUE')", name=op.f('ck_ejecuciones_ml_ck_ejecuciones_ml_origen_valido')),
    sa.CheckConstraint("pipeline IN ('ENTRENAMIENTO', 'PREDICCION')", name=op.f('ck_ejecuciones_ml_ck_ejecuciones_ml_pipeline_valido')),
    sa.ForeignKeyConstraint(['modelo_id'], ['modelos_ml.id'], name=op.f('fk_ejecuciones_ml_modelo_id'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_ejecuciones_ml'))
    )
    op.create_index('ix_ejecuciones_ml_pipeline_fecha_inicio', 'ejecuciones_ml', ['pipeline', 'fecha_inicio'], unique=False)
    op.create_table('productos',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('codigo_sku', sa.String(length=30), nullable=False),
    sa.Column('codigo_barras', sa.String(length=50), nullable=True),
    sa.Column('nombre', sa.String(length=140), nullable=False),
    sa.Column('familia_id', sa.Integer(), nullable=False),
    sa.Column('especie_id', sa.Integer(), nullable=False),
    sa.Column('unidad_id', sa.Integer(), nullable=False),
    sa.Column('presentacion', sa.String(length=40), nullable=True),
    sa.Column('stock_minimo', sa.Numeric(precision=12, scale=2), nullable=False),
    sa.Column('stock_maximo', sa.Numeric(precision=12, scale=2), nullable=True),
    sa.Column('lead_time_dias', sa.Integer(), nullable=True),
    sa.Column('nivel_servicio', sa.Numeric(precision=4, scale=3), nullable=False),
    sa.Column('costo_unitario', sa.Numeric(precision=12, scale=4), nullable=True),
    sa.Column('precio_venta', sa.Numeric(precision=12, scale=4), nullable=True),
    sa.Column('activo', sa.Boolean(), nullable=False),
    sa.Column('creado_en', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('precio_por_caja', sa.Numeric(precision=12, scale=4), nullable=True),
    sa.Column('precio_por_unidad', sa.Numeric(precision=12, scale=4), nullable=True),
    sa.Column('unidades_por_caja', sa.Integer(), nullable=True),
    sa.Column('requiere_lote', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('marca', sa.String(length=60), nullable=True),
    sa.ForeignKeyConstraint(['especie_id'], ['especies.id'], name=op.f('fk_productos_especie_id'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['familia_id'], ['familias.id'], name=op.f('fk_productos_familia_id'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['unidad_id'], ['unidades_medida.id'], name=op.f('fk_productos_unidad_id'), ondelete='RESTRICT'),
    sa.CheckConstraint('unidades_por_caja IS NULL OR unidades_por_caja > 0', name=op.f('ck_productos_ck_productos_unidades_por_caja_positivo')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_productos'))
    )
    op.create_index(op.f('ix_productos_codigo_barras'), 'productos', ['codigo_barras'], unique=True)
    op.create_index(op.f('ix_productos_codigo_sku'), 'productos', ['codigo_sku'], unique=True)
    op.create_index(op.f('ix_productos_marca'), 'productos', ['marca'], unique=False)
    op.create_table('ubicaciones',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('almacen_id', sa.Integer(), nullable=False),
    sa.Column('codigo_qr', sa.String(length=40), nullable=False),
    sa.Column('zona', sa.String(length=20), nullable=True),
    sa.Column('pasillo', sa.String(length=20), nullable=True),
    sa.Column('rack', sa.String(length=20), nullable=True),
    sa.Column('nivel', sa.String(length=20), nullable=True),
    sa.Column('capacidad_max', sa.Numeric(precision=12, scale=2), nullable=True),
    sa.ForeignKeyConstraint(['almacen_id'], ['almacenes.id'], name=op.f('fk_ubicaciones_almacen_id'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_ubicaciones')),
    sa.UniqueConstraint('codigo_qr', name=op.f('uq_ubicaciones_codigo_qr'))
    )
    op.create_table('usuarios',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('rol_id', sa.Integer(), nullable=False),
    sa.Column('username', sa.String(length=50), nullable=False),
    sa.Column('email', sa.String(length=120), nullable=False),
    sa.Column('password_hash', sa.String(length=255), nullable=False),
    sa.Column('nombres', sa.String(length=120), nullable=False),
    sa.Column('activo', sa.Boolean(), nullable=False),
    sa.Column('ultimo_acceso', sa.DateTime(timezone=True), nullable=True),
    sa.Column('creado_en', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['rol_id'], ['roles.id'], name=op.f('fk_usuarios_rol_id'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_usuarios')),
    sa.UniqueConstraint('email', name=op.f('uq_usuarios_email'))
    )
    op.create_index(op.f('ix_usuarios_username'), 'usuarios', ['username'], unique=True)
    op.create_table('activos',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('codigo_interno', sa.String(length=30), nullable=False),
    sa.Column('nombre', sa.String(length=140), nullable=False),
    sa.Column('categoria', sa.String(length=20), nullable=False),
    sa.Column('marca', sa.String(length=60), nullable=True),
    sa.Column('modelo', sa.String(length=60), nullable=True),
    sa.Column('numero_serie', sa.String(length=80), nullable=True),
    sa.Column('anio_compra', sa.SmallInteger(), nullable=True),
    sa.Column('anio_fabricacion', sa.SmallInteger(), nullable=True),
    sa.Column('almacen_id', sa.Integer(), nullable=True),
    sa.Column('responsable_usuario_id', sa.Integer(), nullable=True),
    sa.Column('estado', sa.String(length=15), server_default=sa.text("'OPERATIVO'"), nullable=False),
    sa.Column('valor_compra', sa.Numeric(precision=12, scale=2), nullable=True),
    sa.Column('fecha_compra', sa.Date(), nullable=True),
    sa.Column('observacion', sa.Text(), nullable=True),
    sa.Column('activo', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('creado_en', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("categoria IN ('COMPUTO', 'MAQUINARIA', 'VEHICULO', 'OTRO')", name=op.f('ck_activos_ck_activos_categoria_valida')),
    sa.CheckConstraint("estado IN ('OPERATIVO', 'EN_REPARACION', 'BAJA')", name=op.f('ck_activos_ck_activos_estado_valido')),
    sa.ForeignKeyConstraint(['almacen_id'], ['almacenes.id'], name=op.f('fk_activos_almacen_id'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['responsable_usuario_id'], ['usuarios.id'], name=op.f('fk_activos_responsable_usuario_id'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_activos')),
    sa.UniqueConstraint('codigo_interno', name=op.f('uq_activos_codigo_interno')),
    sa.UniqueConstraint('numero_serie', name=op.f('uq_activos_numero_serie'))
    )
    op.create_table('auditoria',
    sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), nullable=False),
    sa.Column('usuario_id', sa.Integer(), nullable=True),
    sa.Column('tabla_afectada', sa.String(length=60), nullable=False),
    sa.Column('accion', sa.String(length=10), nullable=False),
    sa.Column('registro_id', sa.BigInteger(), nullable=True),
    sa.Column('datos_previos', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('ip_origen', postgresql.INET(), nullable=True),
    sa.Column('fecha', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['usuario_id'], ['usuarios.id'], name=op.f('fk_auditoria_usuario_id'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_auditoria'))
    )
    op.create_index(op.f('ix_auditoria_fecha'), 'auditoria', ['fecha'], unique=False)
    op.create_table('conteos',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('ubicacion_id', sa.Integer(), nullable=False),
    sa.Column('estado', sa.String(length=10), nullable=False),
    sa.Column('observacion', sa.Text(), nullable=True),
    sa.Column('iniciado_por', sa.Integer(), nullable=False),
    sa.Column('iniciado_en', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('cerrado_por', sa.Integer(), nullable=True),
    sa.Column('cerrado_en', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("estado IN ('ABIERTO', 'CERRADO')", name=op.f('ck_conteos_ck_conteos_estado_valido')),
    sa.ForeignKeyConstraint(['cerrado_por'], ['usuarios.id'], name=op.f('fk_conteos_cerrado_por'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['iniciado_por'], ['usuarios.id'], name=op.f('fk_conteos_iniciado_por'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['ubicacion_id'], ['ubicaciones.id'], name=op.f('fk_conteos_ubicacion_id'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_conteos'))
    )
    op.create_table('demanda_historica',
    sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), nullable=False),
    sa.Column('producto_id', sa.Integer(), nullable=False),
    sa.Column('anio', sa.SmallInteger(), nullable=False),
    sa.Column('semana_iso', sa.SmallInteger(), nullable=False),
    sa.Column('fecha_inicio_semana', sa.DateTime(timezone=True), nullable=True),
    sa.Column('cantidad_demandada', sa.Numeric(precision=12, scale=2), nullable=False),
    sa.Column('origen', sa.String(length=15), nullable=False),
    sa.CheckConstraint("origen IN ('SISTEMA', 'CARGA_INICIAL', 'SINTETICO')", name=op.f('ck_demanda_historica_ck_demanda_historica_origen_valido')),
    sa.CheckConstraint('semana_iso BETWEEN 1 AND 53', name=op.f('ck_demanda_historica_ck_demanda_historica_semana_valida')),
    sa.ForeignKeyConstraint(['producto_id'], ['productos.id'], name=op.f('fk_demanda_historica_producto_id'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_demanda_historica'))
    )
    op.create_index('ix_demanda_prod_periodo', 'demanda_historica', ['producto_id', 'anio', 'semana_iso'], unique=True)
    op.create_table('dispositivos',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('uuid_dispositivo', sa.UUID(), nullable=False),
    sa.Column('usuario_id', sa.Integer(), nullable=True),
    sa.Column('modelo', sa.String(length=60), nullable=True),
    sa.Column('user_agent', sa.Text(), nullable=True),
    sa.Column('ultima_sync', sa.DateTime(timezone=True), nullable=True),
    sa.ForeignKeyConstraint(['usuario_id'], ['usuarios.id'], name=op.f('fk_dispositivos_usuario_id'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_dispositivos')),
    sa.UniqueConstraint('uuid_dispositivo', name=op.f('uq_dispositivos_uuid_dispositivo'))
    )
    op.create_table('features_demanda',
    sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), nullable=False),
    sa.Column('producto_id', sa.Integer(), nullable=False),
    sa.Column('anio', sa.SmallInteger(), nullable=False),
    sa.Column('semana_iso', sa.SmallInteger(), nullable=False),
    sa.Column('familia_id', sa.Integer(), nullable=True),
    sa.Column('lag_1', sa.Numeric(precision=12, scale=2), nullable=True),
    sa.Column('lag_2', sa.Numeric(precision=12, scale=2), nullable=True),
    sa.Column('lag_4', sa.Numeric(precision=12, scale=2), nullable=True),
    sa.Column('lag_8', sa.Numeric(precision=12, scale=2), nullable=True),
    sa.Column('media_movil_4', sa.Numeric(precision=12, scale=2), nullable=True),
    sa.Column('media_movil_8', sa.Numeric(precision=12, scale=2), nullable=True),
    sa.Column('mes', sa.SmallInteger(), nullable=True),
    sa.Column('semana_del_anio', sa.SmallInteger(), nullable=True),
    sa.Column('cantidad_producida', sa.Numeric(precision=12, scale=2), nullable=True),
    sa.Column('target', sa.Numeric(precision=12, scale=2), nullable=False),
    sa.Column('creado_en', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('especie_id', sa.Integer(), nullable=True),
    sa.Column('trimestre', sa.SmallInteger(), nullable=True),
    sa.Column('semanas_desde_ultima_venta', sa.Numeric(precision=6, scale=1), nullable=True),
    sa.CheckConstraint('semana_iso BETWEEN 1 AND 53', name=op.f('ck_features_demanda_ck_features_demanda_semana_valida')),
    sa.ForeignKeyConstraint(['especie_id'], ['especies.id'], name=op.f('fk_features_demanda_especie_id'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['familia_id'], ['familias.id'], name=op.f('fk_features_demanda_familia_id'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['producto_id'], ['productos.id'], name=op.f('fk_features_demanda_producto_id'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_features_demanda')),
    sa.UniqueConstraint('producto_id', 'anio', 'semana_iso', name=op.f('uq_features_demanda_producto_id_anio_semana_iso'))
    )
    op.create_table('lotes',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('producto_id', sa.Integer(), nullable=False),
    sa.Column('codigo_lote', sa.String(length=30), nullable=False),
    sa.Column('fecha_produccion', sa.Date(), nullable=True),
    sa.Column('fecha_vencimiento', sa.Date(), nullable=True),
    sa.Column('cantidad_inicial', sa.Numeric(precision=12, scale=2), nullable=False),
    sa.Column('referencia_produccion', sa.String(length=40), nullable=True),
    sa.ForeignKeyConstraint(['producto_id'], ['productos.id'], name=op.f('fk_lotes_producto_id'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_lotes')),
    sa.UniqueConstraint('producto_id', 'codigo_lote', name='uq_lotes_producto_codigo')
    )
    op.create_index(op.f('ix_lotes_fecha_vencimiento'), 'lotes', ['fecha_vencimiento'], unique=False)
    op.create_index('ix_lotes_producto_fecha_vencimiento', 'lotes', ['producto_id', 'fecha_vencimiento'], unique=False)
    op.create_index(op.f('ix_lotes_referencia_produccion'), 'lotes', ['referencia_produccion'], unique=False)
    op.create_table('parametros_rop',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('producto_id', sa.Integer(), nullable=False),
    sa.Column('demanda_diaria_estimada', sa.Numeric(precision=12, scale=4), nullable=True),
    sa.Column('desviacion_estandar_demanda', sa.Numeric(precision=12, scale=4), nullable=True),
    sa.Column('lead_time_dias', sa.Integer(), nullable=True),
    sa.Column('nivel_servicio', sa.Numeric(precision=4, scale=3), server_default=sa.text('0.95'), nullable=False),
    sa.Column('z_valor', sa.Numeric(precision=4, scale=3), server_default=sa.text('1.65'), nullable=False),
    sa.Column('stock_seguridad', sa.Numeric(precision=12, scale=2), nullable=True),
    sa.Column('punto_reorden', sa.Numeric(precision=12, scale=2), nullable=True),
    sa.Column('fecha_calculo', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('origen_lead_time', sa.String(length=15), nullable=True),
    sa.Column('dispersion_lead_time', sa.Numeric(precision=12, scale=4), nullable=True),
    sa.Column('nivel_objetivo', sa.Numeric(precision=12, scale=2), nullable=True),
    sa.CheckConstraint("origen_lead_time IN ('INFERIDO', 'HEREDADO', 'DEFECTO', 'MANUAL')", name=op.f('ck_parametros_rop_ck_parametros_rop_origen_lead_time_valido')),
    sa.ForeignKeyConstraint(['producto_id'], ['productos.id'], name=op.f('fk_parametros_rop_producto_id'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_parametros_rop')),
    sa.UniqueConstraint('producto_id', name=op.f('uq_parametros_rop_producto_id'))
    )
    op.create_table('pedidos',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('cliente_id', sa.Integer(), nullable=False),
    sa.Column('fecha_limite', sa.Date(), nullable=False),
    sa.Column('estado', sa.String(length=15), nullable=False),
    sa.Column('observacion', sa.Text(), nullable=True),
    sa.Column('creado_por', sa.Integer(), nullable=False),
    sa.Column('creado_en', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("estado IN ('PENDIENTE', 'DESPACHADO', 'CANCELADO')", name=op.f('ck_pedidos_ck_pedidos_estado_valido')),
    sa.ForeignKeyConstraint(['cliente_id'], ['clientes.id'], name=op.f('fk_pedidos_cliente_id'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['creado_por'], ['usuarios.id'], name=op.f('fk_pedidos_creado_por'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_pedidos'))
    )
    op.create_index('ix_pedidos_estado_fecha_limite', 'pedidos', ['estado', 'fecha_limite'], unique=False)
    op.create_table('predicciones_demanda',
    sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), nullable=False),
    sa.Column('producto_id', sa.Integer(), nullable=False),
    sa.Column('modelo_id', sa.Integer(), nullable=False),
    sa.Column('anio', sa.SmallInteger(), nullable=False),
    sa.Column('semana_iso', sa.SmallInteger(), nullable=False),
    sa.Column('demanda_predicha', sa.Numeric(precision=12, scale=2), nullable=False),
    sa.Column('fecha_generacion', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('semana_iso BETWEEN 1 AND 53', name=op.f('ck_predicciones_demanda_ck_predicciones_demanda_semana_valida')),
    sa.ForeignKeyConstraint(['modelo_id'], ['modelos_ml.id'], name=op.f('fk_predicciones_demanda_modelo_id'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['producto_id'], ['productos.id'], name=op.f('fk_predicciones_demanda_producto_id'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_predicciones_demanda')),
    sa.UniqueConstraint('producto_id', 'anio', 'semana_iso', 'modelo_id', name=op.f('uq_predicciones_demanda_producto_id_anio_semana_iso_modelo_id'))
    )
    op.create_table('sugerencias_reabastecimiento',
    sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), nullable=False),
    sa.Column('producto_id', sa.Integer(), nullable=False),
    sa.Column('cantidad_sugerida', sa.Numeric(precision=12, scale=2), nullable=False),
    sa.Column('stock_actual_momento', sa.Numeric(precision=12, scale=2), nullable=False),
    sa.Column('punto_reorden_momento', sa.Numeric(precision=12, scale=2), nullable=False),
    sa.Column('estado', sa.String(length=15), server_default=sa.text("'PENDIENTE'"), nullable=False),
    sa.Column('fecha_generacion', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('usuario_decision_id', sa.Integer(), nullable=True),
    sa.Column('fecha_decision', sa.DateTime(timezone=True), nullable=True),
    sa.Column('demanda_predicha_momento', sa.Numeric(precision=12, scale=2), nullable=True),
    sa.Column('fecha_propuesta', sa.Date(), nullable=True),
    sa.Column('fecha_corte', sa.Date(), nullable=True),
    sa.Column('es_nueva', sa.Boolean(), nullable=True),
    sa.Column('algoritmo', sa.String(length=20), nullable=True),
    sa.Column('mase', sa.Numeric(precision=10, scale=4), nullable=True),
    sa.Column('semanas_entrenamiento', sa.Integer(), nullable=True),
    sa.CheckConstraint("estado IN ('PENDIENTE', 'APROBADA', 'RECHAZADA')", name=op.f('ck_sugerencias_reabastecimiento_ck_sugerencias_reabaste_5da7')),
    sa.ForeignKeyConstraint(['producto_id'], ['productos.id'], name=op.f('fk_sugerencias_reabastecimiento_producto_id'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['usuario_decision_id'], ['usuarios.id'], name=op.f('fk_sugerencias_reabastecimiento_usuario_decision_id'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_sugerencias_reabastecimiento'))
    )
    op.create_index('ix_sugerencias_reabastecimiento_producto_id_estado', 'sugerencias_reabastecimiento', ['producto_id', 'estado'], unique=False)
    op.create_table('suscripciones_push',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('usuario_id', sa.Integer(), nullable=False),
    sa.Column('endpoint', sa.Text(), nullable=False),
    sa.Column('clave_p256dh', sa.String(length=255), nullable=False),
    sa.Column('clave_auth', sa.String(length=255), nullable=False),
    sa.Column('user_agent', sa.Text(), nullable=True),
    sa.Column('creada_en', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('ultimo_envio_en', sa.DateTime(timezone=True), nullable=True),
    sa.Column('activa', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.ForeignKeyConstraint(['usuario_id'], ['usuarios.id'], name=op.f('fk_suscripciones_push_usuario_id'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_suscripciones_push')),
    sa.UniqueConstraint('endpoint', name=op.f('uq_suscripciones_push_endpoint'))
    )
    op.create_index('ix_suscripciones_push_usuario', 'suscripciones_push', ['usuario_id', 'activa'], unique=False)
    op.create_table('alertas',
    sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), nullable=False),
    sa.Column('producto_id', sa.Integer(), nullable=True),
    sa.Column('tipo', sa.String(length=20), nullable=False),
    sa.Column('nivel', sa.String(length=10), nullable=False),
    sa.Column('mensaje', sa.Text(), nullable=False),
    sa.Column('valor_referencia', sa.Numeric(precision=12, scale=2), nullable=True),
    sa.Column('valor_actual', sa.Numeric(precision=12, scale=2), nullable=True),
    sa.Column('generada_en', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('atendida_por', sa.Integer(), nullable=True),
    sa.Column('atendida_en', sa.DateTime(timezone=True), nullable=True),
    sa.Column('estado', sa.String(length=15), nullable=False),
    sa.Column('notificada_en', sa.DateTime(timezone=True), nullable=True),
    sa.Column('lote_id', sa.Integer(), nullable=True),
    sa.Column('pedido_id', sa.Integer(), nullable=True),
    sa.CheckConstraint("estado IN ('PENDIENTE', 'ATENDIDA', 'DESCARTADA')", name=op.f('ck_alertas_ck_alertas_estado_valido')),
    sa.CheckConstraint("nivel IN ('ALTA', 'MEDIA', 'BAJA')", name=op.f('ck_alertas_ck_alertas_nivel_valido')),
    sa.CheckConstraint("tipo IN ('MINIMO', 'ROP', 'VENCIMIENTO', 'DESPACHO_PROXIMO', 'DESPACHO_VENCIDO', 'DESPACHO_REALIZADO')", name=op.f('ck_alertas_ck_alertas_tipo_valido')),
    sa.CheckConstraint('producto_id IS NOT NULL OR pedido_id IS NOT NULL', name=op.f('ck_alertas_ck_alertas_producto_o_pedido')),
    sa.ForeignKeyConstraint(['atendida_por'], ['usuarios.id'], name=op.f('fk_alertas_atendida_por'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['lote_id'], ['lotes.id'], name=op.f('fk_alertas_lote_id'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['pedido_id'], ['pedidos.id'], name=op.f('fk_alertas_pedido_id'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['producto_id'], ['productos.id'], name=op.f('fk_alertas_producto_id'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_alertas'))
    )
    op.create_index(op.f('ix_alertas_generada_en'), 'alertas', ['generada_en'], unique=False)
    op.create_index(op.f('ix_alertas_pedido_id'), 'alertas', ['pedido_id'], unique=False)
    op.create_index('ix_alertas_sin_notificar', 'alertas', ['generada_en'], unique=False, postgresql_where=sa.text("notificada_en IS NULL AND estado = 'PENDIENTE'"))
    op.create_table('despachos',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('pedido_id', sa.Integer(), nullable=False),
    sa.Column('fecha_real', sa.DateTime(timezone=True), nullable=False),
    sa.Column('cumplio_plazo', sa.Boolean(), nullable=False),
    sa.Column('observacion', sa.Text(), nullable=True),
    sa.Column('registrado_por', sa.Integer(), nullable=False),
    sa.Column('registrado_en', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['pedido_id'], ['pedidos.id'], name=op.f('fk_despachos_pedido_id'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['registrado_por'], ['usuarios.id'], name=op.f('fk_despachos_registrado_por'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_despachos')),
    sa.UniqueConstraint('pedido_id', name=op.f('uq_despachos_pedido_id'))
    )
    op.create_table('movimientos_inventario',
    sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), nullable=False),
    sa.Column('uuid_operacion', sa.UUID(), nullable=False),
    sa.Column('producto_id', sa.Integer(), nullable=False),
    sa.Column('lote_id', sa.Integer(), nullable=True),
    sa.Column('ubicacion_id', sa.Integer(), nullable=False),
    sa.Column('tipo_movimiento_id', sa.Integer(), nullable=False),
    sa.Column('usuario_id', sa.Integer(), nullable=False),
    sa.Column('cantidad', sa.Numeric(precision=12, scale=2), nullable=False),
    sa.Column('costo_unitario', sa.Numeric(precision=12, scale=4), nullable=True),
    sa.Column('saldo_posterior', sa.Numeric(precision=12, scale=2), nullable=True),
    sa.Column('fecha_movimiento', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('documento_ref', sa.String(length=40), nullable=True),
    sa.Column('fecha_sincronizacion', sa.DateTime(timezone=True), nullable=True),
    sa.Column('observacion', sa.Text(), nullable=True),
    sa.Column('documento_venta_id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), nullable=True),
    sa.Column('registrado_en', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('unidades', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.CheckConstraint('cantidad >= 0 AND unidades >= 0 AND (cantidad > 0 OR unidades > 0)', name=op.f('ck_movimientos_inventario_cantidades_no_negativas')),
    sa.ForeignKeyConstraint(['documento_venta_id'], ['documentos_venta.id'], name=op.f('fk_movimientos_inventario_documento_venta_id'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['lote_id'], ['lotes.id'], name=op.f('fk_movimientos_inventario_lote_id'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['producto_id'], ['productos.id'], name=op.f('fk_movimientos_inventario_producto_id'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['tipo_movimiento_id'], ['tipos_movimiento.id'], name=op.f('fk_movimientos_inventario_tipo_movimiento_id'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['ubicacion_id'], ['ubicaciones.id'], name=op.f('fk_movimientos_inventario_ubicacion_id'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['usuario_id'], ['usuarios.id'], name=op.f('fk_movimientos_inventario_usuario_id'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_movimientos_inventario')),
    sa.UniqueConstraint('uuid_operacion', name=op.f('uq_movimientos_inventario_uuid_operacion'))
    )
    op.create_index('ix_mov_fecha', 'movimientos_inventario', ['fecha_movimiento'], unique=False)
    op.create_index('ix_mov_producto_fecha', 'movimientos_inventario', ['producto_id', 'fecha_movimiento'], unique=False)
    op.create_index(op.f('ix_movimientos_inventario_documento_venta_id'), 'movimientos_inventario', ['documento_venta_id'], unique=False)
    op.create_table('pedido_detalles',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('pedido_id', sa.Integer(), nullable=False),
    sa.Column('producto_id', sa.Integer(), nullable=False),
    sa.Column('cantidad', sa.Numeric(precision=12, scale=2), nullable=False),
    sa.CheckConstraint('cantidad > 0', name=op.f('ck_pedido_detalles_ck_pedido_detalles_cantidad_positiva')),
    sa.ForeignKeyConstraint(['pedido_id'], ['pedidos.id'], name=op.f('fk_pedido_detalles_pedido_id'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['producto_id'], ['productos.id'], name=op.f('fk_pedido_detalles_producto_id'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_pedido_detalles'))
    )
    op.create_index('ix_pedido_detalles_pedido_id', 'pedido_detalles', ['pedido_id'], unique=False)
    op.create_index('ix_pedido_detalles_pedido_producto', 'pedido_detalles', ['pedido_id', 'producto_id'], unique=True)
    op.create_table('stock_actual',
    sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), nullable=False),
    sa.Column('producto_id', sa.Integer(), nullable=False),
    sa.Column('ubicacion_id', sa.Integer(), nullable=False),
    sa.Column('lote_id', sa.Integer(), nullable=True),
    sa.Column('cantidad', sa.Numeric(precision=12, scale=2), server_default='0', nullable=False),
    sa.Column('cantidad_reservada', sa.Numeric(precision=12, scale=2), server_default='0', nullable=False),
    sa.Column('costo_promedio', sa.Numeric(precision=12, scale=4), nullable=True),
    sa.Column('actualizado_en', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('unidades_sueltas', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.ForeignKeyConstraint(['lote_id'], ['lotes.id'], name=op.f('fk_stock_actual_lote_id'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['producto_id'], ['productos.id'], name=op.f('fk_stock_actual_producto_id'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['ubicacion_id'], ['ubicaciones.id'], name=op.f('fk_stock_actual_ubicacion_id'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_stock_actual')),
    sa.UniqueConstraint('producto_id', 'ubicacion_id', 'lote_id', name='uq_stock_actual_producto_ubicacion_lote', postgresql_nulls_not_distinct=True)
    )
    op.create_index('ix_stock_actual_lote_id', 'stock_actual', ['lote_id'], unique=False)
    op.create_table('sync_log',
    sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), nullable=False),
    sa.Column('uuid_operacion', sa.UUID(), nullable=False),
    sa.Column('dispositivo_id', sa.Integer(), nullable=True),
    sa.Column('encolado_en', sa.DateTime(timezone=True), nullable=True),
    sa.Column('recibido_en', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('estado', sa.String(length=15), nullable=False),
    sa.Column('intentos', sa.SmallInteger(), nullable=False),
    sa.Column('mensaje_error', sa.Text(), nullable=True),
    sa.ForeignKeyConstraint(['dispositivo_id'], ['dispositivos.id'], name=op.f('fk_sync_log_dispositivo_id'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_sync_log'))
    )
    op.create_index('ix_sync_uuid', 'sync_log', ['uuid_operacion'], unique=False)
    op.create_table('conteo_detalles',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('conteo_id', sa.Integer(), nullable=False),
    sa.Column('producto_id', sa.Integer(), nullable=False),
    sa.Column('cantidad_sistema', sa.Numeric(precision=12, scale=2), nullable=False),
    sa.Column('cantidad_fisica', sa.Numeric(precision=12, scale=2), nullable=False),
    sa.Column('diferencia', sa.Numeric(precision=12, scale=2), nullable=False),
    sa.Column('movimiento_id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), nullable=True),
    sa.Column('capturado_por', sa.Integer(), nullable=False),
    sa.Column('capturado_en', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('unidades_sistema', sa.Integer(), server_default='0', nullable=False),
    sa.Column('unidades_fisicas', sa.Integer(), server_default='0', nullable=False),
    sa.Column('diferencia_unidades', sa.Integer(), server_default='0', nullable=False),
    sa.ForeignKeyConstraint(['capturado_por'], ['usuarios.id'], name=op.f('fk_conteo_detalles_capturado_por'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['conteo_id'], ['conteos.id'], name=op.f('fk_conteo_detalles_conteo_id'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['movimiento_id'], ['movimientos_inventario.id'], name=op.f('fk_conteo_detalles_movimiento_id'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['producto_id'], ['productos.id'], name=op.f('fk_conteo_detalles_producto_id'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_conteo_detalles')),
    sa.UniqueConstraint('conteo_id', 'producto_id', name=op.f('uq_conteo_detalles_conteo_id_producto_id'))
    )

    op.execute(FN_ACTUALIZAR_STOCK)
    op.execute(FN_KARDEX_INMUTABLE)
    for sql in TRIGGERS:
        op.execute(sql)

    for sql in SEMILLAS:
        op.execute(sql)

    # alembic_version ya existe en este punto: Alembic la crea antes de migrar.
    for tabla in TABLAS_CON_RLS:
        op.execute(f"ALTER TABLE public.{tabla} ENABLE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.execute("ALTER TABLE public.alembic_version DISABLE ROW LEVEL SECURITY")
    op.drop_table('conteo_detalles')
    op.drop_index('ix_sync_uuid', table_name='sync_log')
    op.drop_table('sync_log')
    op.drop_index('ix_stock_actual_lote_id', table_name='stock_actual')
    op.drop_table('stock_actual')
    op.drop_index('ix_pedido_detalles_pedido_producto', table_name='pedido_detalles')
    op.drop_index('ix_pedido_detalles_pedido_id', table_name='pedido_detalles')
    op.drop_table('pedido_detalles')
    op.drop_index(op.f('ix_movimientos_inventario_documento_venta_id'), table_name='movimientos_inventario')
    op.drop_index('ix_mov_producto_fecha', table_name='movimientos_inventario')
    op.drop_index('ix_mov_fecha', table_name='movimientos_inventario')
    op.drop_table('movimientos_inventario')
    op.drop_table('despachos')
    op.drop_index('ix_alertas_sin_notificar', table_name='alertas', postgresql_where=sa.text("notificada_en IS NULL AND estado = 'PENDIENTE'"))
    op.drop_index(op.f('ix_alertas_pedido_id'), table_name='alertas')
    op.drop_index(op.f('ix_alertas_generada_en'), table_name='alertas')
    op.drop_table('alertas')
    op.drop_index('ix_suscripciones_push_usuario', table_name='suscripciones_push')
    op.drop_table('suscripciones_push')
    op.drop_index('ix_sugerencias_reabastecimiento_producto_id_estado', table_name='sugerencias_reabastecimiento')
    op.drop_table('sugerencias_reabastecimiento')
    op.drop_table('predicciones_demanda')
    op.drop_index('ix_pedidos_estado_fecha_limite', table_name='pedidos')
    op.drop_table('pedidos')
    op.drop_table('parametros_rop')
    op.drop_index(op.f('ix_lotes_referencia_produccion'), table_name='lotes')
    op.drop_index('ix_lotes_producto_fecha_vencimiento', table_name='lotes')
    op.drop_index(op.f('ix_lotes_fecha_vencimiento'), table_name='lotes')
    op.drop_table('lotes')
    op.drop_table('features_demanda')
    op.drop_table('dispositivos')
    op.drop_index('ix_demanda_prod_periodo', table_name='demanda_historica')
    op.drop_table('demanda_historica')
    op.drop_table('conteos')
    op.drop_index(op.f('ix_auditoria_fecha'), table_name='auditoria')
    op.drop_table('auditoria')
    op.drop_table('activos')
    op.drop_index(op.f('ix_usuarios_username'), table_name='usuarios')
    op.drop_table('usuarios')
    op.drop_table('ubicaciones')
    op.drop_index(op.f('ix_productos_marca'), table_name='productos')
    op.drop_index(op.f('ix_productos_codigo_sku'), table_name='productos')
    op.drop_index(op.f('ix_productos_codigo_barras'), table_name='productos')
    op.drop_table('productos')
    op.drop_index('ix_ejecuciones_ml_pipeline_fecha_inicio', table_name='ejecuciones_ml')
    op.drop_table('ejecuciones_ml')
    op.drop_index(op.f('ix_documentos_venta_anulado_en'), table_name='documentos_venta')
    op.drop_table('documentos_venta')
    op.drop_table('unidades_medida')
    op.drop_table('tipos_movimiento')
    op.drop_table('roles')
    op.drop_table('proveedores')
    op.drop_index('ux_modelos_ml_activo', table_name='modelos_ml', postgresql_where=sa.text('activo = true'))
    op.drop_table('modelos_ml')
    op.drop_index('ix_indicadores_semanales_anio_semana', table_name='indicadores_semanales')
    op.drop_table('indicadores_semanales')
    op.drop_table('familias')
    op.drop_table('especies')
    op.drop_table('clientes')
    op.drop_table('almacenes')
    op.execute("DROP FUNCTION IF EXISTS public.fn_kardex_inmutable()")
    op.execute("DROP FUNCTION IF EXISTS public.fn_actualizar_stock()")
