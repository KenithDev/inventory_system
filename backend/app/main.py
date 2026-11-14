"""Punto de entrada de la API."""
import importlib
import logging
import pkgutil
from contextlib import asynccontextmanager
from types import ModuleType

from fastapi import APIRouter, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.core.config import settings
from app.core.errores import registrar_manejadores_errores
from app.core.scheduler import detener_scheduler, iniciar_scheduler


@asynccontextmanager
async def lifespan(aplicacion: FastAPI):
    if not settings.es_prueba:
        iniciar_scheduler()
    yield
    detener_scheduler()


app = FastAPI(
    title="Sistema de Gestión de Inventarios — API",
    description=(
        "Aplicación web progresiva basada en machine learning para optimizar "
        "la gestión de inventarios de una fábrica de conservas en Chancay."
    ),
    version="0.1.0",
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json",
    lifespan=lifespan,
)

REGEX_RED_LOCAL = (
    r"^https?://("
    r"192\.168\.\d{1,3}\.\d{1,3}"
    r"|10\.\d{1,3}\.\d{1,3}\.\d{1,3}"
    r"|172\.(1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}"
    r")(:\d+)?$"
)

logger = logging.getLogger(__name__)


@app.middleware("http")
async def convertir_errores_no_controlados(request: Request, call_next):
    """Devuelve un 500 en JSON en lugar de dejar reventar la petición.

    Importa el orden: este middleware se registra ANTES que el de CORS, así
    que queda por dentro y su respuesta sí pasa por él. Cuando una excepción
    escapa hasta Starlette, la respuesta de error se genera por encima del
    middleware de CORS y sale sin la cabecera `Access-Control-Allow-Origin`;
    el navegador entonces la descarta y muestra un error de CORS que no tiene
    nada que ver con la causa real —una caída de la base de datos, por
    ejemplo—. Convirtiéndola aquí, el frontend recibe el motivo de verdad.
    """
    try:
        return await call_next(request)
    except Exception:  # noqa: BLE001
        logger.exception("Error no controlado en %s %s", request.method, request.url.path)
        return JSONResponse(
            status_code=500,
            content={"detail": "Error interno del servidor. Revisa los registros."},
        )


# En desarrollo se abre la red local para poder probar desde el celular; en
# producción manda lo que diga CORS_ORIGIN_REGEX, si está configurado.
_regex_origen = settings.cors_origin_regex.strip() or (
    REGEX_RED_LOCAL if settings.es_desarrollo else ""
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_list,
    allow_origin_regex=_regex_origen or None,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def registrar_routers(aplicacion: FastAPI, paquete: str = "app.api.v1") -> list[str]:
    """Importa cada módulo de `paquete` y monta su atributo `router` si existe."""
    modulo: ModuleType = importlib.import_module(paquete)
    montados: list[str] = []

    for info in sorted(pkgutil.iter_modules(modulo.__path__), key=lambda m: m.name):
        if info.name.startswith("_"):
            continue
        submodulo = importlib.import_module(f"{paquete}.{info.name}")
        router = getattr(submodulo, "router", None)
        if isinstance(router, APIRouter):
            aplicacion.include_router(router, prefix="/api/v1")
            montados.append(info.name)

    return montados


ROUTERS_MONTADOS = registrar_routers(app)
registrar_manejadores_errores(app)


@app.get("/", include_in_schema=False)
def raiz() -> dict[str, object]:
    return {
        "sistema": "Gestión de Inventarios — Fábrica de conservas, Chancay",
        "version": app.version,
        "modulos_activos": ROUTERS_MONTADOS,
        "documentacion": "/docs",
        "salud": "/api/v1/health",
    }
