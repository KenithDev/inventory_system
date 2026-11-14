"""Pruebas de app/core/deps.py — control de acceso por rol (RF01).

Criterio de aceptación de la tarjeta:
    "Un usuario con rol almacen recibe 403 al llamar a un endpoint restringido
     a administrador."

No requieren PostgreSQL: se sustituye la sesión de base de datos por un doble
de prueba mediante dependency_overrides. Así la prueba se ejecuta en cualquier
máquina y en la integración continua sin levantar un contenedor.
"""
from types import SimpleNamespace

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.core.database import get_db
from app.core.deps import requiere_rol, usuario_actual
from app.core.security import crear_access_token, crear_refresh_token

# ─────────────────────── Dobles de prueba ───────────────────────

def usuario_falso(id_: int, rol: str | None, activo: bool = True):
    """Imita lo justo de app.models.Usuario que usa la dependencia."""
    return SimpleNamespace(
        id=id_,
        username=f"usuario{id_}",
        activo=activo,
        rol=SimpleNamespace(nombre=rol) if rol else None,
    )


class SesionFalsa:
    """Sustituye a la Session de SQLAlchemy: solo implementa scalar()."""

    def __init__(self, usuario=None):
        self.usuario = usuario

    def scalar(self, *_args, **_kwargs):
        return self.usuario


def construir_app(usuario_en_bd) -> FastAPI:
    """App mínima con un endpoint restringido a administrador."""
    app = FastAPI()

    @app.get("/solo-admin")
    def solo_admin(usuario=Depends(requiere_rol("administrador"))):
        return {"ok": True, "usuario": usuario.username}

    @app.get("/admin-o-almacen")
    def admin_o_almacen(usuario=Depends(requiere_rol("administrador", "almacen"))):
        return {"ok": True, "rol": usuario.rol.nombre}

    @app.get("/quien-soy")
    def quien_soy(usuario=Depends(usuario_actual)):
        return {"id": usuario.id}

    app.dependency_overrides[get_db] = lambda: SesionFalsa(usuario_en_bd)
    return app


def cliente(usuario_en_bd) -> TestClient:
    return TestClient(construir_app(usuario_en_bd))


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# ═══════════════════════ 403: autenticado pero sin permiso ═══════════════════

def test_almacen_recibe_403_en_endpoint_de_administrador():
    """CRITERIO DE ACEPTACIÓN PRINCIPAL DE LA TARJETA."""
    usuario = usuario_falso(2, "almacen")
    r = cliente(usuario).get("/solo-admin", headers=auth(crear_access_token(2, "almacen")))

    assert r.status_code == 403
    assert "no tiene permiso" in r.json()["detail"]
    assert "administrador" in r.json()["detail"]


def test_gerencia_tambien_recibe_403_en_endpoint_de_administrador():
    usuario = usuario_falso(3, "gerencia")
    r = cliente(usuario).get("/solo-admin", headers=auth(crear_access_token(3, "gerencia")))
    assert r.status_code == 403


def test_usuario_sin_rol_recibe_403():
    usuario = usuario_falso(4, None)
    r = cliente(usuario).get("/solo-admin", headers=auth(crear_access_token(4, "ninguno")))
    assert r.status_code == 403


# ═══════════════════════ 200: el rol correcto sí pasa ════════════════════════

def test_administrador_accede_a_su_endpoint():
    usuario = usuario_falso(1, "administrador")
    r = cliente(usuario).get(
        "/solo-admin", headers=auth(crear_access_token(1, "administrador"))
    )
    assert r.status_code == 200
    assert r.json()["ok"] is True


@pytest.mark.parametrize("rol", ["administrador", "almacen"])
def test_endpoint_con_varios_roles_permitidos(rol):
    usuario = usuario_falso(5, rol)
    r = cliente(usuario).get("/admin-o-almacen", headers=auth(crear_access_token(5, rol)))
    assert r.status_code == 200
    assert r.json()["rol"] == rol


def test_gerencia_no_entra_donde_solo_van_admin_y_almacen():
    usuario = usuario_falso(6, "gerencia")
    r = cliente(usuario).get(
        "/admin-o-almacen", headers=auth(crear_access_token(6, "gerencia"))
    )
    assert r.status_code == 403


# ═══════════════════════ 401: no se sabe quién es ════════════════════════════

def test_sin_cabecera_authorization_es_401():
    r = cliente(usuario_falso(1, "administrador")).get("/solo-admin")
    assert r.status_code == 401
    assert r.headers["WWW-Authenticate"] == "Bearer"


def test_token_invalido_es_401():
    r = cliente(usuario_falso(1, "administrador")).get(
        "/solo-admin", headers=auth("token.completamente.falso")
    )
    assert r.status_code == 401


def test_refresh_token_no_sirve_para_llamar_a_la_api():
    """Un refresh token dura días: no debe abrir endpoints."""
    usuario = usuario_falso(1, "administrador")
    r = cliente(usuario).get("/solo-admin", headers=auth(crear_refresh_token(1)))
    assert r.status_code == 401


def test_usuario_borrado_es_401():
    """El token es válido pero el usuario ya no está en la base de datos."""
    r = cliente(None).get("/quien-soy", headers=auth(crear_access_token(99, "administrador")))
    assert r.status_code == 401
    assert "ya no existe" in r.json()["detail"]


def test_usuario_desactivado_es_401():
    """Desactivar una cuenta corta el acceso al instante, sin esperar a que
    caduque el token. Es la razón por la que se consulta la base de datos."""
    usuario = usuario_falso(7, "administrador", activo=False)
    r = cliente(usuario).get(
        "/solo-admin", headers=auth(crear_access_token(7, "administrador"))
    )
    assert r.status_code == 401
    assert "desactivada" in r.json()["detail"]


# ═══════════════════════ Uso incorrecto de la propia API ═════════════════════

def test_requiere_rol_sin_argumentos_falla_al_construirse():
    """Mejor un error al arrancar que un endpoint abierto por descuido."""
    with pytest.raises(ValueError):
        requiere_rol()
