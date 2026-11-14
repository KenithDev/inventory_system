"""Pruebas del pipeline ML por nodos — app/ml/pipeline/.  RF08.

1. El núcleo ordena los nodos por dependencias, rechaza ciclos y se detiene
   en el primer nodo que falla u omite.
2. `ejecutar_entrenamiento` / `ejecutar_prediccion` dejan SIEMPRE una fila en
   `ejecuciones_ml` —también cuando falla un nodo—, que es lo que faltaba para
   saber desde la aplicación por qué no había modelo activo.
"""
from decimal import Decimal

import numpy as np
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.ml import pipeline as ml_pipeline
from app.ml.pipeline import Nodo, Pipeline, PipelineOmitido
from app.models import (
    Base,
    DemandaHistorica,
    EjecucionML,
    Especie,
    Familia,
    FeatureDemanda,
    ModeloML,
    MovimientoInventario,
    ParametroROP,
    PrediccionDemanda,
    Producto,
    StockActual,
    SugerenciaReabastecimiento,
    TipoMovimiento,
    UnidadMedida,
)

TABLAS = [
    Familia.__table__, Especie.__table__, UnidadMedida.__table__, Producto.__table__,
    DemandaHistorica.__table__, FeatureDemanda.__table__, ModeloML.__table__,
    PrediccionDemanda.__table__, ParametroROP.__table__, StockActual.__table__,
    SugerenciaReabastecimiento.__table__, TipoMovimiento.__table__,
    MovimientoInventario.__table__, EjecucionML.__table__,
]


# ═══════════════════════ núcleo ═══════════════════════

def _nodo(nombre, *deps, funcion=None):
    return Nodo(nombre, nombre, funcion or (lambda ctx: {"nodo": nombre}), tuple(deps))


def test_ordena_por_dependencias_aunque_se_declaren_desordenados():
    p = Pipeline("X", [_nodo("c", "b"), _nodo("b", "a"), _nodo("a")])
    assert [n.nombre for n in p.nodos] == ["a", "b", "c"]


def test_rechaza_ciclos():
    with pytest.raises(ValueError, match="ciclo"):
        Pipeline("X", [_nodo("a", "b"), _nodo("b", "a")])


def test_rechaza_dependencias_inexistentes():
    with pytest.raises(ValueError, match="inexistentes"):
        Pipeline("X", [_nodo("a", "fantasma")])


def test_un_nodo_omitido_detiene_el_resto_sin_ser_error():
    def omitir(ctx):
        raise PipelineOmitido("faltan datos")

    p = Pipeline("X", [_nodo("a"), _nodo("b", "a", funcion=omitir), _nodo("c", "b")])
    ctx = p.correr(None)

    assert ctx.estado == "OMITIDO"
    assert [r["estado"] for r in ctx.resultados] == ["EXITO", "OMITIDO", "PENDIENTE"]
    assert ctx.motivo == "faltan datos"


def test_un_error_se_relanza_salvo_que_se_capture():
    def romper(ctx):
        raise RuntimeError("boom")

    p = Pipeline("X", [_nodo("a", funcion=romper)])
    with pytest.raises(RuntimeError):
        p.correr(None)

    ctx = p.correr(None, capturar=True)
    assert ctx.estado == "ERROR"
    assert "boom" in ctx.resultados[0]["error"]


# ═══════════════════════ registro en ejecuciones_ml ═══════════════════════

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
def con_demanda(sesion):
    fam = Familia(codigo="FIL", nombre="FILETE")
    esp = Especie(codigo="CAB", nombre="Caballa")
    uni = UnidadMedida(nombre="Caja", abreviatura="CJA")
    sesion.add_all([fam, esp, uni])
    sesion.flush()
    rng = np.random.default_rng(1)
    for sku in ("A", "B"):
        p = Producto(
            codigo_sku=f"FIL-{sku}", nombre=sku, familia_id=fam.id, especie_id=esp.id,
            unidad_id=uni.id, stock_minimo=Decimal("1"), activo=True,
        )
        sesion.add(p)
        sesion.flush()
        for semana in range(1, 13):
            sesion.add(DemandaHistorica(
                producto_id=p.id, anio=2026, semana_iso=semana, origen="SISTEMA",
                cantidad_demandada=Decimal(str(round(float(rng.uniform(5, 40)), 2))),
            ))
    sesion.commit()


def test_entrenamiento_exitoso_queda_registrado_con_todos_sus_nodos(
    sesion, con_demanda, tmp_path
):
    ejecucion = ml_pipeline.ejecutar_entrenamiento(
        sesion, origen="MANUAL", ruta_artifacts=str(tmp_path)
    )
    sesion.commit()

    assert ejecucion.estado == "EXITO"
    assert ejecucion.modelo_id is not None
    assert all(n["estado"] == "EXITO" for n in ejecucion.nodos)
    nombres = [n["nombre"] for n in ejecucion.nodos]
    assert {"entrenar_lightgbm", "entrenar_xgboost", "seleccionar_modelo"} <= set(nombres)

    modelo = sesion.get(ModeloML, ejecucion.modelo_id)
    assert modelo.algoritmo in ("lightgbm", "xgboost")
    assert set(modelo.hiperparametros["comparacion"]) == {"lightgbm", "xgboost"}


def test_sin_historia_el_entrenamiento_se_registra_como_omitido(sesion, tmp_path):
    ejecucion = ml_pipeline.ejecutar_entrenamiento(sesion, ruta_artifacts=str(tmp_path))
    sesion.commit()

    assert ejecucion.estado == "OMITIDO"
    assert sesion.scalar(select(ModeloML)) is None


def test_un_fallo_deshace_lo_escrito_pero_deja_el_registro(
    sesion, con_demanda, tmp_path, monkeypatch
):
    def romper(*args, **kwargs):
        raise RuntimeError("disco lleno")

    monkeypatch.setattr("app.ml.train.guardar_modelo", romper)
    ejecucion = ml_pipeline.ejecutar_entrenamiento(sesion, ruta_artifacts=str(tmp_path))
    sesion.commit()

    assert ejecucion.estado == "ERROR"
    assert "disco lleno" in ejecucion.error
    assert sesion.scalar(select(ModeloML)) is None
    assert sesion.scalar(select(EjecucionML.estado)) == "ERROR"


def test_prediccion_sin_modelo_activo_se_registra_como_omitida(sesion, con_demanda):
    ejecucion = ml_pipeline.ejecutar_prediccion(sesion)
    sesion.commit()

    assert ejecucion.estado == "OMITIDO"
    assert "modelo activo" in ejecucion.error


def test_entrenar_y_predecir_genera_predicciones_recursivas(sesion, con_demanda, tmp_path):
    ml_pipeline.ejecutar_entrenamiento(sesion, ruta_artifacts=str(tmp_path))
    ejecucion = ml_pipeline.ejecutar_prediccion(sesion)
    sesion.commit()

    assert ejecucion.estado == "EXITO"
    predicciones = sesion.scalars(select(PrediccionDemanda)).all()
    assert len(predicciones) == 2 * 4  # 2 productos x 4 semanas de horizonte
    assert all(p.demanda_predicha >= 0 for p in predicciones)
