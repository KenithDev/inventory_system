"""Primitivas de seguridad: hash de contraseñas y tokens JWT."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from jose import JWTError, jwt
from passlib.context import CryptContext
from pydantic import BaseModel

from app.core.config import settings

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

BCRYPT_MAX_BYTES = 72


class PasswordDemasiadoLarga(ValueError):
    """La contraseña supera el límite de 72 bytes que admite bcrypt."""


def crear_hash(password: str) -> str:
    """Devuelve el hash bcrypt de una contraseña en claro."""
    if len(password.encode("utf-8")) > BCRYPT_MAX_BYTES:
        raise PasswordDemasiadoLarga(
            f"La contraseña no puede superar los {BCRYPT_MAX_BYTES} bytes."
        )
    return pwd_context.hash(password)


def verificar_password(password_plano: str, password_hash: str) -> bool:
    """Comprueba una contraseña contra su hash. Nunca lanza excepción."""
    try:
        return pwd_context.verify(password_plano, password_hash)
    except (ValueError, TypeError):
        return False


TipoToken = Literal["access", "refresh"]


class TokenPayload(BaseModel):
    """Contenido validado de un token ya decodificado."""

    sub: str
    rol: str | None = None
    type: TipoToken
    exp: datetime
    iat: datetime


def _crear_token(
    subject: str | int,
    tipo: TipoToken,
    expira_en: timedelta,
    extra: dict[str, Any] | None = None,
) -> str:
    ahora = datetime.now(timezone.utc)
    payload: dict[str, Any] = {
        "sub": str(subject),
        "type": tipo,
        "iat": ahora,
        "exp": ahora + expira_en,
    }
    if extra:
        payload.update(extra)
    return jwt.encode(payload, settings.secret_key, algorithm=settings.algorithm)


def crear_access_token(
    subject: str | int,
    rol: str,
    expira_en: timedelta | None = None,
) -> str:
    """Token de corta duración que autoriza las llamadas a la API."""
    return _crear_token(
        subject,
        "access",
        expira_en or timedelta(minutes=settings.access_token_expire_minutes),
        {"rol": rol},
    )


def crear_refresh_token(
    subject: str | int,
    expira_en: timedelta | None = None,
) -> str:
    """Token de larga duración cuyo único uso es pedir un access token nuevo."""
    return _crear_token(
        subject,
        "refresh",
        expira_en or timedelta(days=settings.refresh_token_expire_days),
    )


class TokenInvalido(Exception):
    """El token está mal formado, ha caducado o no es del tipo esperado."""


def decodificar_token(token: str, tipo_esperado: TipoToken = "access") -> TokenPayload:
    """Verifica la firma y la vigencia del token, y comprueba su tipo."""
    try:
        datos = jwt.decode(token, settings.secret_key, algorithms=[settings.algorithm])
    except JWTError as exc:
        raise TokenInvalido(f"Token inválido o expirado: {exc}") from exc

    try:
        payload = TokenPayload(**datos)
    except Exception as exc:  # noqa: BLE001 — payload con forma inesperada
        raise TokenInvalido("El contenido del token no tiene el formato esperado.") from exc

    if payload.type != tipo_esperado:
        raise TokenInvalido(
            f"Se esperaba un token de tipo '{tipo_esperado}' y se recibió '{payload.type}'."
        )

    return payload
