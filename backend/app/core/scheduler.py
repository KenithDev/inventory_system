"""Jobs programados — indicadores semanales (RF12-14) y ML (RF08-10)."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger

from app.core.config import settings
from app.core.database import SessionLocal
from app.services.kpi import calcular_y_guardar_semana_actual
from app.services.push import notificar_pendientes

logger = logging.getLogger(__name__)

_scheduler: BackgroundScheduler | None = None


def _job_indicadores_semanales() -> None:
    db = SessionLocal()
    try:
        fila = calcular_y_guardar_semana_actual(db)
        db.commit()
        logger.info("Indicador semanal calculado: %s-W%02d", fila.anio, fila.semana_iso)
    except Exception:
        db.rollback()
        logger.exception("Falló el cálculo semanal de indicadores.")
    finally:
        db.close()


def _job_entrenar_modelo(origen: str = "SCHEDULER") -> None:
    from app.ml.pipeline import ejecutar_entrenamiento, ejecutar_prediccion

    db = SessionLocal()
    try:
        # El pipeline incorpora las ventas del kardex (nodo `extraer_ventas`) y
        # deja su rastro en `ejecuciones_ml` aunque falle: aquí solo se confirma.
        ejecucion = ejecutar_entrenamiento(db, origen=origen)
        db.commit()
        logger.info("Entrenamiento ML: %s (%s)", ejecucion.estado, ejecucion.error or "ok")
        # Un modelo nuevo sin predicciones deja el módulo vacío hasta las 02:00.
        if ejecucion.estado == "EXITO":
            ejecutar_prediccion(db, origen=origen)
            db.commit()
    except Exception:
        db.rollback()
        logger.exception("Falló el entrenamiento semanal del modelo de demanda.")
    finally:
        db.close()


def _job_predecir_demanda() -> None:
    from app.ml.pipeline import ejecutar_prediccion

    db = SessionLocal()
    try:
        ejecucion = ejecutar_prediccion(db, origen="SCHEDULER")
        db.commit()
        logger.info("Predicción diaria: %s (%s)", ejecucion.estado, ejecucion.error or "ok")
    except Exception:
        db.rollback()
        logger.exception("Falló la predicción diaria de demanda.")
    finally:
        db.close()


def _job_entrenar_si_no_hay_modelo() -> None:
    """Al arrancar: sin modelo activo utilizable, entrena ya en vez de esperar al lunes.

    El job semanal es un cron en memoria: si el servidor estaba caído o se
    reinició justo el lunes a la 01:00, no había modelo hasta la semana
    siguiente, y el módulo de ML quedaba vacío sin explicación.
    """
    from pathlib import Path

    from sqlalchemy import select

    from app.models import ModeloML

    db = SessionLocal()
    try:
        ruta = db.scalar(select(ModeloML.ruta_artefacto).where(ModeloML.activo.is_(True)))
    finally:
        db.close()
    # Un redeploy sin volumen borra el .pkl pero deja la fila activa: cuenta
    # igual que no tener modelo.
    if ruta is None or not Path(ruta).exists():
        _job_entrenar_modelo(origen="ARRANQUE")


def _job_alertas_vencimiento() -> None:
    from app.services.lotes import generar_alertas_vencimiento

    db = SessionLocal()
    try:
        creadas = generar_alertas_vencimiento(db)
        db.commit()
        if creadas:
            logger.info("Alertas de vencimiento generadas: %s", creadas)
    except Exception:
        db.rollback()
        logger.exception("Falló la generación de alertas de vencimiento de lotes.")
    finally:
        db.close()


def _job_alertas_pedidos() -> None:
    from app.services.pedidos_alertas import generar_alertas_pedidos

    db = SessionLocal()
    try:
        creadas = generar_alertas_pedidos(db)
        db.commit()
        if creadas:
            logger.info("Alertas de despacho generadas: %s", creadas)
    except Exception:
        db.rollback()
        logger.exception("Falló la generación de alertas de despacho.")
    finally:
        db.close()


def _job_notificar_alertas() -> None:
    db = SessionLocal()
    try:
        enviadas = notificar_pendientes(db)
        db.commit()
        if enviadas:
            logger.info("Push: %s alertas notificadas por el job de respaldo.", enviadas)
    except Exception:
        db.rollback()
        logger.exception("Falló el envío de notificaciones push pendientes.")
    finally:
        db.close()


def iniciar_scheduler() -> BackgroundScheduler:
    """Arranca el scheduler si no está corriendo ya. Idempotente."""
    global _scheduler
    if _scheduler is not None:
        return _scheduler

    # Un job que no pudo correr a su hora (servidor ocupado o recién
    # levantado) se ejecuta una vez al recuperarse, dentro de la hora de gracia.
    sch = BackgroundScheduler(
        timezone=settings.tz, job_defaults={"coalesce": True, "misfire_grace_time": 3600},
    )
    sch.add_job(
        _job_indicadores_semanales,
        CronTrigger(day_of_week="sun", hour=23, minute=0, timezone=settings.tz),
        id="indicadores_semanales",
        replace_existing=True,
    )
    sch.add_job(
        _job_entrenar_modelo,
        CronTrigger(day_of_week="mon", hour=1, minute=0, timezone=settings.tz),
        id="entrenar_modelo",
        replace_existing=True,
    )
    sch.add_job(
        _job_predecir_demanda,
        CronTrigger(hour=2, minute=0, timezone=settings.tz),
        id="predecir_demanda",
        replace_existing=True,
    )
    sch.add_job(
        _job_entrenar_si_no_hay_modelo,
        DateTrigger(run_date=datetime.now(ZoneInfo(settings.tz)) + timedelta(seconds=30)),
        id="entrenar_si_no_hay_modelo",
        replace_existing=True,
    )
    sch.add_job(
        _job_alertas_vencimiento,
        CronTrigger(hour=3, minute=0, timezone=settings.tz),
        id="alertas_vencimiento",
        replace_existing=True,
    )
    sch.add_job(
        _job_alertas_pedidos,
        CronTrigger(hour=6, minute=0, timezone=settings.tz),
        id="alertas_pedidos",
        replace_existing=True,
    )
    sch.add_job(
        _job_notificar_alertas,
        CronTrigger(minute="*/5", timezone=settings.tz),
        id="notificar_alertas",
        replace_existing=True,
    )
    sch.start()
    _scheduler = sch
    return sch


def detener_scheduler() -> None:
    global _scheduler
    if _scheduler is not None:
        _scheduler.shutdown(wait=False)
        _scheduler = None
