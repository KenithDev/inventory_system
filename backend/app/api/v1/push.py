"""Suscripción a las notificaciones push de alertas.  Cubre el RF05."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.deps import UsuarioActual, administrador_o_almacen
from app.models import SuscripcionPush, Usuario
from app.services.push import ROLES_NOTIFICADOS, enviar_a_suscripcion, notificar_pendientes

router = APIRouter(prefix="/push", tags=["Notificaciones"])


class ClavePublica(BaseModel):
    clave_publica: str
    disponible: bool


class ClavesNavegador(BaseModel):
    p256dh: str
    auth: str


class SuscripcionEntrada(BaseModel):
    endpoint: str = Field(min_length=1)
    keys: ClavesNavegador
    user_agent: str | None = None


class EstadoSuscripcion(BaseModel):
    activa: bool
    dispositivos: int


@router.get("/clave-publica", response_model=ClavePublica, summary="Clave pública VAPID")
def clave_publica() -> ClavePublica:
    """No requiere sesión: es pública por definición y el navegador la necesita."""
    return ClavePublica(
        clave_publica=settings.vapid_clave_publica,
        disponible=settings.push_configurado,
    )


@router.post(
    "/suscribir",
    response_model=EstadoSuscripcion,
    status_code=status.HTTP_201_CREATED,
    summary="Registrar este dispositivo",
)
def suscribir(
    datos: SuscripcionEntrada,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(administrador_o_almacen),
) -> EstadoSuscripcion:
    """Guarda la suscripción del navegador actual."""
    if not settings.push_configurado:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Las notificaciones no están configuradas en el servidor. "
                "Falta generar las claves VAPID."
            ),
        )

    existente = db.scalar(
        select(SuscripcionPush).where(SuscripcionPush.endpoint == datos.endpoint)
    )

    if existente:
        existente.usuario_id = usuario.id
        existente.clave_p256dh = datos.keys.p256dh
        existente.clave_auth = datos.keys.auth
        existente.user_agent = datos.user_agent
        existente.activa = True
    else:
        db.add(
            SuscripcionPush(
                usuario_id=usuario.id,
                endpoint=datos.endpoint,
                clave_p256dh=datos.keys.p256dh,
                clave_auth=datos.keys.auth,
                user_agent=datos.user_agent,
            )
        )

    db.commit()
    return _estado(db, usuario.id)


@router.delete(
    "/suscribir",
    response_model=EstadoSuscripcion,
    summary="Dar de baja este dispositivo",
)
def desuscribir(
    endpoint: str,
    db: Session = Depends(get_db),
    usuario: UsuarioActual = None,
) -> EstadoSuscripcion:
    fila = db.scalar(select(SuscripcionPush).where(SuscripcionPush.endpoint == endpoint))
    if fila is not None:
        fila.activa = False
        db.commit()
    return _estado(db, usuario.id)


@router.get("/estado", response_model=EstadoSuscripcion, summary="Estado de la suscripción")
def estado(db: Session = Depends(get_db), usuario: UsuarioActual = None) -> EstadoSuscripcion:
    return _estado(db, usuario.id)


def _estado(db: Session, usuario_id: int) -> EstadoSuscripcion:
    filas = db.scalars(
        select(SuscripcionPush).where(
            SuscripcionPush.usuario_id == usuario_id,
            SuscripcionPush.activa.is_(True),
        )
    ).all()
    return EstadoSuscripcion(activa=bool(filas), dispositivos=len(filas))


@router.post(
    "/prueba",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Enviar una notificación de prueba",
)
def prueba(
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(administrador_o_almacen),
) -> Response:
    """Comprueba el circuito completo sin esperar a que baje el stock."""
    suscripciones = db.scalars(
        select(SuscripcionPush).where(
            SuscripcionPush.usuario_id == usuario.id,
            SuscripcionPush.activa.is_(True),
        )
    ).all()

    if not suscripciones:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Este usuario no tiene ningún dispositivo suscrito.",
        )

    carga = {
        "titulo": "Notificación de prueba",
        "cuerpo": "Si ves esto, las alertas de stock llegarán a este dispositivo.",
        "url": "/alertas",
        "etiqueta": "prueba",
    }
    for suscripcion in suscripciones:
        if not enviar_a_suscripcion(suscripcion, carga):
            suscripcion.activa = False
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/reenviar-pendientes", summary="Forzar el envío de alertas sin notificar")
def reenviar_pendientes(
    db: Session = Depends(get_db),
    _: Usuario = Depends(administrador_o_almacen),
) -> dict[str, int]:
    """Reenvío manual de las alertas que quedaron sin notificar."""
    enviadas = notificar_pendientes(db)
    db.commit()
    return {"alertas_notificadas": enviadas}


@router.get("/roles-notificados", summary="Roles que reciben avisos")
def roles_notificados(_: UsuarioActual = None) -> dict[str, list[str]]:
    """A diferencia de `/clave-publica`, esto no tiene por qué ser público."""
    return {"roles": list(ROLES_NOTIFICADOS)}
