"""Verificación de salud del servicio."""
from datetime import datetime

from fastapi import APIRouter, Depends, status
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db

router = APIRouter(tags=["Salud"])


@router.get("/health", summary="Estado del servicio y de la base de datos")
def health(db: Session = Depends(get_db)):
    detalle: dict[str, object] = {
        "servicio": "ok",
        "entorno": settings.environment,
        "hora": datetime.now().isoformat(timespec="seconds"),
    }
    try:
        db.execute(text("SELECT 1"))
        detalle["base_datos"] = "ok"
        version = db.execute(text("SHOW server_version")).scalar()
        detalle["postgres"] = version
        tablas = db.execute(
            text(
                "SELECT count(*) FROM information_schema.tables "
                "WHERE table_schema = 'public'"
            )
        ).scalar()
        detalle["tablas"] = tablas
    except Exception as exc:  # noqa: BLE001
        detalle["base_datos"] = "error"
        detalle["mensaje"] = str(exc)[:200]
        return JSONResponse(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, content=detalle)

    return detalle
