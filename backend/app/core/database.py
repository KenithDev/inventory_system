"""Motor de base de datos, sesión y dependencia de FastAPI."""
from collections.abc import Generator
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    """Devuelve el motor, creándolo la primera vez que se pide."""
    return create_engine(
        settings.database_url,
        pool_pre_ping=True,
        pool_size=10,
        max_overflow=20,
        echo=False,
    )


@lru_cache(maxsize=1)
def get_sessionmaker() -> sessionmaker:
    return sessionmaker(
        bind=get_engine(), autocommit=False, autoflush=False, class_=Session
    )


def SessionLocal() -> Session:  # noqa: N802 — se conserva el nombre convencional
    """Abre una sesión nueva. Úsalo en scripts; dentro de la API usa get_db()."""
    return get_sessionmaker()()


def get_db() -> Generator[Session, None, None]:
    """Dependencia de FastAPI: abre una sesión por petición y la cierra siempre."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
