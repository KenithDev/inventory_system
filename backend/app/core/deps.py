"""Dependencias de FastAPI para autenticación y control de acceso."""
from __future__ import annotations

from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.core.database import get_db
from app.core.security import TokenInvalido, decodificar_token
from app.models import Usuario

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/login", auto_error=False)

CABECERA_AUTH = {"WWW-Authenticate": "Bearer"}


def _no_autenticado(detalle: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detalle,
        headers=CABECERA_AUTH,
    )


def usuario_actual(
    token: Annotated[str | None, Depends(oauth2_scheme)],
    db: Annotated[Session, Depends(get_db)],
) -> Usuario:
    """Resuelve el usuario a partir del token de acceso."""
    if not token:
        raise _no_autenticado("No se envió el token de autenticación.")

    try:
        payload = decodificar_token(token, tipo_esperado="access")
    except TokenInvalido as exc:
        raise _no_autenticado(str(exc)) from exc

    try:
        usuario_id = int(payload.sub)
    except (TypeError, ValueError) as exc:
        raise _no_autenticado("El identificador del token no es válido.") from exc

    usuario = db.scalar(
        select(Usuario).options(joinedload(Usuario.rol)).where(Usuario.id == usuario_id)
    )

    if usuario is None:
        raise _no_autenticado("El usuario del token ya no existe.")

    if not usuario.activo:
        raise _no_autenticado("La cuenta está desactivada.")

    return usuario


UsuarioActual = Annotated[Usuario, Depends(usuario_actual)]


def requiere_rol(*roles_permitidos: str):
    """Construye una dependencia que exige que el usuario tenga uno de los roles."""
    if not roles_permitidos:
        raise ValueError("requiere_rol() necesita al menos un rol.")

    permitidos = set(roles_permitidos)

    def verificar(usuario: UsuarioActual) -> Usuario:
        rol = usuario.rol.nombre if usuario.rol else None

        if rol not in permitidos:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f"El rol '{rol or 'sin rol'}' no tiene permiso para esta operación. "
                    f"Se requiere: {', '.join(sorted(permitidos))}."
                ),
            )
        return usuario

    return verificar


solo_administrador = requiere_rol("administrador")
administrador_o_almacen = requiere_rol("administrador", "almacen")
administrador_o_gerencia = requiere_rol("administrador", "gerencia")
cualquier_rol = requiere_rol("administrador", "almacen", "gerencia")
