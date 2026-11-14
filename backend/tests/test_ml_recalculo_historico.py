import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal

import numpy as np
import pandas as pd
import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.ml import features, predict, recalculo_historico
from app.models import (
    Base,
    Especie,
    Familia,
    ModeloML,
    MovimientoInventario,
    ParametroROP,
    Producto,
    StockActual,
    SugerenciaReabastecimiento,
    TipoMovimiento,
    UnidadMedida,
)

TABLAS = [
    Familia.__table__,
    Especie.__table__,
    UnidadMedida.__table__,
    Producto.__table__,
    TipoMovimiento.__table__,
    MovimientoInventario.__table__,
    StockActual.__table__,
    ModeloML.__table__,
    ParametroROP.__table__,
    SugerenciaReabastecimiento.__table__,
]

INICIO = date(2026, 1, 5)
PRIMER_CORTE = INICIO + timedelta(weeks=12)


class _ModeloConstante:
    def predict(self, X) -> np.ndarray:
        return np.full(len(X), 70.0)


@pytest.fixture
def sesion():
    motor = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(motor, tables=TABLAS)
    db = sessionmaker(bind=motor, autoflush=False)()
    try:
        yield db
    finally:
        db.close()
        Base.metadata.drop_all(motor, tables=TABLAS)


@pytest.fixture
def modelo_fijo(monkeypatch):
    monkeypatch.setattr(
        recalculo_historico, "_evaluar_y_entrenar",
        lambda entrenable, n_splits: (
            "lightgbm", {"lightgbm": {"mase": 0.5}}, _ModeloConstante()
        ),
    )


def _movimiento(db, producto, codigo, fecha, cantidad=0, unidades=0):
    tipo = db.scalar(select(TipoMovimiento).where(TipoMovimiento.codigo == codigo))
    db.add(MovimientoInventario(
        uuid_operacion=uuid.uuid4(), producto_id=producto.id, ubicacion_id=1,
        tipo_movimiento_id=tipo.id, usuario_id=1, cantidad=Decimal(cantidad), unidades=unidades,
        fecha_movimiento=datetime.combine(fecha, datetime.min.time()),
    ))


@pytest.fixture
def producto(sesion):
    fam, esp = Familia(codigo="F", nombre="Fam"), Especie(codigo="E", nombre="Esp")
    uni = UnidadMedida(nombre="Caja", abreviatura="CJA")
    sesion.add_all([
        fam, esp, uni,
        TipoMovimiento(codigo="ENT_PRODUCCION", nombre="Producción", naturaleza="+"),
        TipoMovimiento(codigo="SAL_VENTA", nombre="Venta", naturaleza="-"),
    ])
    sesion.flush()
    p = Producto(
        codigo_sku="SKU", nombre="Producto", familia_id=fam.id, especie_id=esp.id,
        unidad_id=uni.id, stock_minimo=Decimal("0"), lead_time_dias=7,
        unidades_por_caja=24, activo=True,
    )
    sesion.add(p)
    sesion.flush()

    _movimiento(sesion, p, "ENT_PRODUCCION", INICIO - timedelta(days=1), cantidad=120)
    for semana in range(12):
        _movimiento(sesion, p, "SAL_VENTA", INICIO + timedelta(weeks=semana), cantidad=10)
    sesion.flush()
    return p


def _calcular(sesion, hasta=PRIMER_CORTE):
    return recalculo_historico.ejecutar(sesion, PRIMER_CORTE, hasta)


def test_lunes_entre_arranca_en_el_primer_lunes_del_rango():
    assert recalculo_historico.lunes_entre(date(2026, 7, 27), date(2026, 8, 3)) == [
        date(2026, 7, 27), date(2026, 8, 3),
    ]
    assert recalculo_historico.lunes_entre(date(2026, 7, 28), date(2026, 8, 9)) == [
        date(2026, 8, 3),
    ]


def test_stock_a_la_fecha_excluye_el_dia_de_corte_y_convierte_unidades(sesion, producto):
    _movimiento(sesion, producto, "ENT_PRODUCCION", PRIMER_CORTE, cantidad=500)
    _movimiento(sesion, producto, "ENT_PRODUCCION", PRIMER_CORTE, cantidad=1, unidades=12)
    sesion.flush()
    movimientos = recalculo_historico.leer_movimientos(sesion)

    assert recalculo_historico.stock_a_la_fecha(movimientos, PRIMER_CORTE)[producto.id] == 0
    assert recalculo_historico.stock_a_la_fecha(
        movimientos, PRIMER_CORTE + timedelta(days=1)
    )[producto.id] == 501.5


def test_un_movimiento_futuro_no_cambia_lo_ya_calculado(sesion, producto, modelo_fijo):
    antes = _calcular(sesion)[0]

    _movimiento(sesion, producto, "SAL_VENTA", PRIMER_CORTE, cantidad=1)
    _movimiento(sesion, producto, "ENT_PRODUCCION", PRIMER_CORTE + timedelta(days=2), cantidad=900)
    sesion.flush()
    despues = _calcular(sesion)[0]

    assert despues.stock_actual_momento == antes.stock_actual_momento
    assert despues.punto_reorden_momento == antes.punto_reorden_momento
    assert despues.cantidad_sugerida == antes.cantidad_sugerida


def test_periodo_bajo_rop_se_marca_nuevo_una_vez_y_reabre_tras_recuperarse(
    sesion, producto, modelo_fijo
):
    segundo, tercero, cuarto = (PRIMER_CORTE + timedelta(weeks=n) for n in (1, 2, 3))
    _movimiento(sesion, producto, "ENT_PRODUCCION", segundo, cantidad=900)
    _movimiento(sesion, producto, "SAL_VENTA", tercero, cantidad=900)
    sesion.flush()

    filas = _calcular(sesion, hasta=cuarto)

    assert [(f.fecha_corte, f.es_nueva) for f in filas] == [
        (PRIMER_CORTE, True), (segundo, False), (cuarto, True),
    ]


def test_calcula_con_las_formulas_del_sistema(sesion, producto, modelo_fijo):
    fila = _calcular(sesion)[0]

    assert fila.demanda_predicha_momento == Decimal("70.00")
    assert fila.punto_reorden_momento == Decimal("70.00")
    assert fila.cantidad_sugerida == Decimal("210.00")
    assert fila.fecha_propuesta == PRIMER_CORTE + timedelta(days=7)
    assert fila.algoritmo == "lightgbm"
    assert fila.semanas_entrenamiento == 12


def test_sin_semanas_suficientes_no_genera_filas(sesion, producto, modelo_fijo):
    assert recalculo_historico.ejecutar(sesion, INICIO, INICIO + timedelta(weeks=2)) == []


def test_horizonte_con_pocas_semanas_deja_los_lags_numericos():
    demanda = pd.DataFrame({
        "producto_id": [1] * 5,
        "anio": [2026] * 5,
        "semana_iso": [1, 2, 3, 4, 5],
        "cantidad_demandada": [10.0] * 5,
    })

    horizonte = features.horizonte_desde_serie(demanda, {1: 1}, {1: 1}, {}, semanas=1)

    assert horizonte["lag_8"].dtype == float
    assert horizonte["lag_8"].isna().all()


def test_ejecutar_no_escribe_y_guardar_solo_toca_las_sugerencias(sesion, producto, modelo_fijo):
    filas = _calcular(sesion)
    sesion.commit()
    assert sesion.scalar(select(func.count()).select_from(SugerenciaReabastecimiento)) == 0

    recalculo_historico.guardar(sesion, filas)
    sesion.commit()

    assert sesion.scalar(select(func.count()).select_from(SugerenciaReabastecimiento)) == 1
    for modelo in (ModeloML, ParametroROP):
        assert sesion.scalar(select(func.count()).select_from(modelo)) == 0


def test_guardar_inserta_la_fila_y_se_puede_repetir(sesion, producto, modelo_fijo):
    assert recalculo_historico.guardar(sesion, _calcular(sesion)) == (1, 0)
    assert recalculo_historico.guardar(sesion, _calcular(sesion)) == (0, 1)

    s = sesion.scalar(select(SugerenciaReabastecimiento))
    assert s.estado == "PENDIENTE"
    assert s.fecha_corte == PRIMER_CORTE
    assert s.cantidad_sugerida == Decimal("210.00")
    assert s.punto_reorden_momento == Decimal("70.00")
    assert s.es_nueva is True


def test_guardar_omite_lo_que_el_job_ya_sugirio(sesion, producto, modelo_fijo):
    sesion.add(SugerenciaReabastecimiento(
        producto_id=producto.id, cantidad_sugerida=Decimal("210.00"),
        stock_actual_momento=Decimal("0"), punto_reorden_momento=Decimal("70.00"),
    ))
    sesion.flush()

    assert recalculo_historico.guardar(sesion, _calcular(sesion)) == (0, 1)


def test_fila_historica_no_frena_la_del_job_diario(sesion, producto, modelo_fijo):
    recalculo_historico.guardar(sesion, _calcular(sesion))
    sesion.add(ParametroROP(
        producto_id=producto.id, punto_reorden=Decimal("70"), nivel_objetivo=Decimal("210"),
        lead_time_dias=7,
    ))
    sesion.flush()

    predict.generar_sugerencias(sesion, hoy=PRIMER_CORTE)

    filas = sesion.scalars(select(SugerenciaReabastecimiento)).all()
    assert sorted(f.fecha_corte is None for f in filas) == [False, True]
