"""Pruebas de app/api/v1/auth.py contra la aplicación REAL (app.main.app).

Complementa a test_permisos.py, que prueba requiere_rol() de forma aislada
con una app mínima creada solo para el test. Aquí se golpea el endpoint de
producción /api/v1/auth/usuarios —montado por el auto-descubrimiento de
routers, tal como lo vería un cliente real— para demostrar el criterio de
aceptación también de punta a punta:

    "Un usuario con rol almacen recibe 403 al llamar a un endpoint
     restringido a administrador."

No requieren PostgreSQL: se reemplazan get_db y usuario_actual por dobles de
prueba mediante dependency_overrides, igual que en test_permisos.py.
"""
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.core.database import get_db
from app.core.deps import usuario_actual
from app.main import app


@pytest.fixture(autouse=True)
def _limpiar_overrides():
    """Evita que los overrides de un test se filtren a otros archivos de prueba."""
    yield
    app.dependency_overrides.clear()


def usuario_falso(id_: int, rol: str | None, activo: bool = True):
    return SimpleNamespace(
        id=id_,
        username=f"usuario{id_}",
        email=f"usuario{id_}@fabrica.pe",
        nombres=f"Usuario de prueba {id_}",
        activo=activo,
        rol=SimpleNamespace(nombre=rol) if rol else None,
    )


class SesionFalsaLista:
    """Doble de Session que responde a .scalars(...).all() con una lista fija."""

    def __init__(self, usuarios):
        self._usuarios = usuarios

    def scalars(self, *_args, **_kwargs):
        return SimpleNamespace(all=lambda: self._usuarios)


class SesionSinUsuarios:
    """Doble de Session que simula que ningún usuario coincide con el login."""

    def scalar(self, *_args, **_kwargs):
        return None


def cliente_como(usuario) -> TestClient:
    app.dependency_overrides[usuario_actual] = lambda: usuario
    return TestClient(app)


# ═══════════════ GET /api/v1/auth/usuarios (endpoint real, admin-only) ═══════

def test_endpoint_real_usuarios_devuelve_403_a_almacen():
    """CRITERIO DE ACEPTACIÓN DE LA TARJETA, contra el endpoint de producción."""
    r = cliente_como(usuario_falso(2, "almacen")).get("/api/v1/auth/usuarios")
    assert r.status_code == 403
    assert "administrador" in r.json()["detail"]


def test_endpoint_real_usuarios_devuelve_403_a_gerencia():
    r = cliente_como(usuario_falso(3, "gerencia")).get("/api/v1/auth/usuarios")
    assert r.status_code == 403


def test_endpoint_real_usuarios_permite_administrador():
    admin = usuario_falso(1, "administrador")
    app.dependency_overrides[get_db] = lambda: SesionFalsaLista([admin])
    r = cliente_como(admin).get("/api/v1/auth/usuarios")
    assert r.status_code == 200
    cuerpo = r.json()
    assert len(cuerpo) == 1
    assert cuerpo[0]["username"] == "usuario1"
    assert cuerpo[0]["rol"] == "administrador"


def test_endpoint_real_usuarios_sin_token_es_401():
    r = TestClient(app).get("/api/v1/auth/usuarios")
    assert r.status_code == 401


# ═══════════════════════ GET /api/v1/auth/me ══════════════════════════════

def test_me_devuelve_el_perfil_del_usuario_autenticado():
    r = cliente_como(usuario_falso(9, "gerencia")).get("/api/v1/auth/me")
    assert r.status_code == 200
    cuerpo = r.json()
    assert cuerpo["id"] == 9
    assert cuerpo["rol"] == "gerencia"


# ═══════════════════════ POST /api/v1/auth/login ══════════════════════════
# El camino feliz (contraseña correcta) requiere PostgreSQL real porque exige
# un hash bcrypt válido en la base; se prueba manualmente contra PostgreSQL/Docker
# y queda cubierto por los tests de crear_hash/verificar_password en
# test_security.py. Aquí solo se prueba el rechazo, que no depende de datos.

def test_login_con_usuario_inexistente_es_401():
    app.dependency_overrides[get_db] = lambda: SesionSinUsuarios()
    r = TestClient(app).post(
        "/api/v1/auth/login",
        data={"username": "no-existe", "password": "cualquiera"},
    )
    assert r.status_code == 401
    assert r.json()["detail"] == "Usuario o contraseña incorrectos."


def test_login_sin_form_data_es_error_de_validacion():
    """OAuth2PasswordRequestForm exige username y password: sin ellos, 422."""
    r = TestClient(app).post("/api/v1/auth/login", data={})
    assert r.status_code == 422
