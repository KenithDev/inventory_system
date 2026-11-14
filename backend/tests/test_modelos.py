
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from app.models import Base

TABLAS_ESPERADAS = {
    # Módulo 1 — seguridad
    "roles", "usuarios", "auditoria", "dispositivos", "suscripciones_push",
    # Módulo 1 — maestros
    "familias", "especies", "unidades_medida", "proveedores", "clientes",
    "almacenes", "ubicaciones", "productos", "lotes",
    # Módulo 2 — operación
    "tipos_movimiento", "movimientos_inventario", "stock_actual",
    "sync_log", "alertas", "demanda_historica",
    # Módulo Despachos — RF11
    "pedidos", "pedido_detalles", "despachos",
    # Módulo Conteos — RF15
    "conteos", "conteo_detalles",
    # Módulo Indicadores — RF12-14
    "indicadores_semanales",
    # Módulo ML — RF08-10
    "features_demanda", "modelos_ml", "predicciones_demanda",
    "parametros_rop", "sugerencias_reabastecimiento", "ejecuciones_ml",
    # Bloque B — Activos fijos (Plan de Fase 2)
    "activos",
    # Bloque E — Documentos de venta (Plan de Fase 2)
    "documentos_venta",
}


def test_todas_las_tablas_estan_declaradas():
    assert set(Base.metadata.tables) == TABLAS_ESPERADAS


def test_el_esquema_genera_ddl_valido_de_postgres():
    dialecto = postgresql.dialect()
    for tabla in Base.metadata.sorted_tables:
        ddl = str(CreateTable(tabla).compile(dialect=dialecto))
        assert ddl.startswith("\nCREATE TABLE")


def test_uuid_operacion_es_unico():
    
    col = Base.metadata.tables["movimientos_inventario"].c.uuid_operacion
    assert col.unique is True
    assert col.nullable is False


def test_kardex_no_admite_cantidades_negativas():

    tabla = Base.metadata.tables["movimientos_inventario"]
    checks = {c.name for c in tabla.constraints if type(c).__name__ == "CheckConstraint"}
    
    assert "ck_movimientos_inventario_cantidades_no_negativas" in checks


def test_stock_actual_tiene_unicidad_por_producto_ubicacion_lote():

    tabla = Base.metadata.tables["stock_actual"]
    pk = [c.name for c in tabla.primary_key.columns]
    assert pk == ["id"]

    unicos = [c for c in tabla.constraints if type(c).__name__ == "UniqueConstraint"]
    assert any(
        [col.name for col in u.columns] == ["producto_id", "ubicacion_id", "lote_id"]
        for u in unicos
    )


def test_demanda_historica_no_admite_periodos_duplicados():

    tabla = Base.metadata.tables["demanda_historica"]
    unicos = [ix for ix in tabla.indexes if ix.unique]
    assert any(
        [c.name for c in ix.columns] == ["producto_id", "anio", "semana_iso"]
        for ix in unicos
    )


def test_productos_tiene_los_parametros_del_rop():
    
    cols = set(Base.metadata.tables["productos"].c.keys())
    assert {"lead_time_dias", "nivel_servicio", "stock_minimo", "stock_maximo"} <= cols
