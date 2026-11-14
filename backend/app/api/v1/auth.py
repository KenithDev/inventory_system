"""Autenticación (RF01): inicio de sesión, refresco de token y perfil propio."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.core.database import get_db
from app.core.deps import UsuarioActual, solo_administrador
from app.core.security import (
    TokenInvalido,
    crear_access_token,
    crear_refresh_token,
    decodificar_token,
    verificar_password,
)
from app.models import Usuario

router = APIRouter(prefix="/auth", tags=["Autenticación"])

CABECERA_AUTH = {"WWW-Authenticate": "Bearer"}


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"


class RefreshRequest(BaseModel):
    refresh_token: str


class AccessTokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


class UsuarioPerfil(BaseModel):
    id: int
    username: str
    email: str
    nombres: str
    rol: str


def _perfil(usuario: Usuario) -> UsuarioPerfil:
    return UsuarioPerfil(
        id=usuario.id,
        username=usuario.username,
        email=usuario.email,
        nombres=usuario.nombres,
        rol=usuario.rol.nombre if usuario.rol else "",
    )


@router.post("/login", response_model=TokenResponse, summary="Iniciar sesión")
def login(
    credenciales: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db),
) -> TokenResponse:
    """Valida usuario/contraseña y devuelve un access token y un refresh token."""
    usuario = db.scalar(
        select(Usuario)
        .options(joinedload(Usuario.rol))
        .where(Usuario.username == credenciales.username)
    )

    if usuario is None or not verificar_password(credenciales.password, usuario.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Usuario o contraseña incorrectos.",
            headers=CABECERA_AUTH,
        )

    if not usuario.activo:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="La cuenta está desactivada.",
            headers=CABECERA_AUTH,
        )

    rol = usuario.rol.nombre if usuario.rol else ""
    return TokenResponse(
        access_token=crear_access_token(usuario.id, rol),
        refresh_token=crear_refresh_token(usuario.id),
    )


@router.post("/refresh", response_model=AccessTokenResponse, summary="Renovar el access token")
def refresh(payload: RefreshRequest, db: Session = Depends(get_db)) -> AccessTokenResponse:
    """Cambia un refresh token vigente por un access token nuevo."""
    try:
        datos = decodificar_token(payload.refresh_token, tipo_esperado="refresh")
    except TokenInvalido as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers=CABECERA_AUTH,
        ) from exc

    try:
        usuario_id = int(datos.sub)
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="El identificador del token no es válido.",
            headers=CABECERA_AUTH,
        ) from exc

    usuario = db.scalar(
        select(Usuario).options(joinedload(Usuario.rol)).where(Usuario.id == usuario_id)
    )
    if usuario is None or not usuario.activo:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="El usuario ya no existe o está desactivado.",
            headers=CABECERA_AUTH,
        )

    rol = usuario.rol.nombre if usuario.rol else ""
    return AccessTokenResponse(access_token=crear_access_token(usuario.id, rol))


@router.get("/me", response_model=UsuarioPerfil, summary="Perfil del usuario autenticado")
def me(usuario: UsuarioActual) -> UsuarioPerfil:
    return _perfil(usuario)


@router.get(
    "/usuarios",
    response_model=list[UsuarioPerfil],
    summary="Listar usuarios (solo administrador)",
)
def listar_usuarios(
    _: Usuario = Depends(solo_administrador),
    db: Session = Depends(get_db),
) -> list[UsuarioPerfil]:
    """Endpoint real restringido a administrador."""
    usuarios = db.scalars(select(Usuario).options(joinedload(Usuario.rol))).all()
    return [_perfil(u) for u in usuarios]
