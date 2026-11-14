"""Pruebas de app/core/security.py — RF01.

No requieren base de datos: son funciones puras.
    pytest tests/test_security.py
"""
from datetime import timedelta

import pytest
from jose import jwt

from app.core.config import settings
from app.core.security import (
    PasswordDemasiadoLarga,
    TokenInvalido,
    crear_access_token,
    crear_hash,
    crear_refresh_token,
    decodificar_token,
    verificar_password,
)

CLAVE = "Chancay2026!"


# ─────────────────────── Hash de contraseñas ───────────────────────

def test_ciclo_hash_verificar():
    """Criterio de aceptación de la tarjeta: el ciclo hash-verificar funciona."""
    hash_generado = crear_hash(CLAVE)

    assert hash_generado != CLAVE, "La contraseña no debe guardarse en claro"
    assert hash_generado.startswith("$2b$"), "Debe ser un hash bcrypt"
    assert verificar_password(CLAVE, hash_generado) is True


def test_password_incorrecta_no_verifica():
    hash_generado = crear_hash(CLAVE)
    assert verificar_password("otra-clave", hash_generado) is False
    assert verificar_password("", hash_generado) is False
    assert verificar_password(CLAVE.lower(), hash_generado) is False


def test_dos_hashes_de_la_misma_clave_son_distintos():
    """bcrypt aplica una sal aleatoria: dos hashes nunca coinciden."""
    a, b = crear_hash(CLAVE), crear_hash(CLAVE)
    assert a != b
    assert verificar_password(CLAVE, a)
    assert verificar_password(CLAVE, b)


def test_hash_corrupto_no_revienta():
    """Un hash inválido devuelve False, no una excepción."""
    assert verificar_password(CLAVE, "esto-no-es-un-hash") is False
    assert verificar_password(CLAVE, "") is False


def test_password_de_mas_de_72_bytes_se_rechaza():
    """bcrypt trunca a 72 bytes; aceptarlo en silencio sería un fallo de seguridad."""
    with pytest.raises(PasswordDemasiadoLarga):
        crear_hash("a" * 73)

    # El límite es de BYTES, no de caracteres: los acentos ocupan dos.
    with pytest.raises(PasswordDemasiadoLarga):
        crear_hash("á" * 37)          # 74 bytes en UTF-8

    crear_hash("a" * 72)              # justo en el límite: no debe fallar


# ─────────────────────── Tokens JWT ───────────────────────

def test_access_token_lleva_sub_rol_y_tipo():
    token = crear_access_token(7, "almacen")
    payload = decodificar_token(token, tipo_esperado="access")

    assert payload.sub == "7", "El claim sub debe ser cadena (RFC 7519)"
    assert payload.rol == "almacen"
    assert payload.type == "access"
    assert payload.exp > payload.iat


def test_refresh_token_no_lleva_rol():
    """El rol se relee de la base de datos al refrescar, no se arrastra."""
    payload = decodificar_token(crear_refresh_token(7), tipo_esperado="refresh")
    assert payload.sub == "7"
    assert payload.rol is None
    assert payload.type == "refresh"


def test_un_refresh_token_no_sirve_como_access_token():
    """Sin esta comprobación, un refresh robado daría acceso durante días."""
    refresh = crear_refresh_token(7)
    with pytest.raises(TokenInvalido, match="access"):
        decodificar_token(refresh, tipo_esperado="access")


def test_token_expirado_se_rechaza():
    caducado = crear_access_token(7, "almacen", expira_en=timedelta(seconds=-10))
    with pytest.raises(TokenInvalido):
        decodificar_token(caducado)


def test_token_firmado_con_otra_clave_se_rechaza():
    """Nadie puede fabricarse un token sin conocer SECRET_KEY."""
    falso = jwt.encode(
        {"sub": "1", "rol": "administrador", "type": "access"},
        "clave-del-atacante",
        algorithm=settings.algorithm,
    )
    with pytest.raises(TokenInvalido):
        decodificar_token(falso)


def test_token_manipulado_se_rechaza():
    token = crear_access_token(7, "almacen")
    cabecera, cuerpo, firma = token.split(".")
    manipulado = f"{cabecera}.{cuerpo}.{firma[:-4]}xxxx"
    with pytest.raises(TokenInvalido):
        decodificar_token(manipulado)


def test_texto_cualquiera_no_es_un_token():
    for basura in ("", "abc", "a.b.c", "Bearer xyz"):
        with pytest.raises(TokenInvalido):
            decodificar_token(basura)
