"""Pipelines ML como grafos de nodos, y su registro en `ejecuciones_ml`.  RF08."""
from __future__ import annotations

import threading
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.core.config import settings
from app.ml.pipeline.entrenamiento import pipeline_entrenamiento
from app.ml.pipeline.nucleo import Contexto, Nodo, Pipeline, PipelineOmitido
from app.ml.pipeline.prediccion import pipeline_prediccion
from app.models import EjecucionML

RUTA_ARTIFACTS = "app/ml/artifacts"
N_SPLITS = 4

#: Un solo pipeline a la vez: el botón "Reentrenar" y el scheduler comparten
#: proceso y escribirían las mismas filas.
_CANDADO = threading.Lock()


class PipelineOcupado(RuntimeError):
    """Ya hay un pipeline ML corriendo en este proceso."""


__all__ = [
    "Contexto", "Nodo", "Pipeline", "PipelineOcupado", "PipelineOmitido",
    "pipeline_entrenamiento", "pipeline_prediccion",
    "ejecutar_entrenamiento", "ejecutar_prediccion",
]


def _ahora() -> datetime:
    return datetime.now(ZoneInfo(settings.tz))


def _correr_y_registrar(db: Session, pipeline: Pipeline, origen: str, **parametros) -> EjecucionML:
    """Corre el pipeline y deja SIEMPRE una fila en `ejecuciones_ml`.

    Si un nodo falla se deshace todo lo que el pipeline había escrito, pero el
    registro del fallo se guarda igual: el llamador solo tiene que hacer commit.
    """
    if not _CANDADO.acquire(blocking=False):
        raise PipelineOcupado("Ya hay un entrenamiento o una predicción en curso.")
    try:
        inicio = _ahora()
        contexto = pipeline.correr(db, capturar=True, **parametros)
    finally:
        _CANDADO.release()
    if contexto.excepcion is not None:
        db.rollback()

    modelo = contexto.datos.get("modelo_fila")
    ejecucion = EjecucionML(
        pipeline=pipeline.nombre,
        origen=origen,
        estado=contexto.estado,
        nodos=contexto.resultados,
        error=contexto.motivo,
        modelo_id=getattr(modelo, "id", None) if contexto.excepcion is None else None,
        fecha_inicio=inicio,
        fecha_fin=_ahora(),
    )
    db.add(ejecucion)
    db.flush()
    return ejecucion


def ejecutar_entrenamiento(
    db: Session, origen: str = "SCHEDULER", ruta_artifacts: str = RUTA_ARTIFACTS,
    n_splits: int = N_SPLITS,
) -> EjecucionML:
    return _correr_y_registrar(
        db, pipeline_entrenamiento(), origen, ruta_artifacts=ruta_artifacts, n_splits=n_splits,
    )


def ejecutar_prediccion(db: Session, origen: str = "SCHEDULER") -> EjecucionML:
    return _correr_y_registrar(db, pipeline_prediccion(), origen)
