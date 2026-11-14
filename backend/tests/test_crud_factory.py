"""Pruebas de app/core/crud_factory.py.

Monta una app mínima (no app.main) con dos catálogos de prueba construidos
por la fábrica: uno con el juego completo de opciones (código único, chequeo
de "en uso", crear/actualizar/eliminar) y otro de solo lectura, para cubrir
los `incluir_*=False`. Usa Familia/Especie/Producto/Almacen/Ubicacion
—ya definidos en app/models/maestros.py— como los catálogos de prueba.
"""
from types import SimpleNamespace

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.crud_factory import registrar_crud_simple
from app.core.database import get_db
from app.core.deps import usuario_actual
from app.core.errores import registrar_manejadores_errores
from app.models import Almacen, Base, Especie, Familia, Producto, Ubicacion, UnidadMedida

TABLAS = [
    Familia.__table__,
    Especie.__table__,
    UnidadMedida.__table__,
    Producto.__table__,
    Almacen.__table__,
    Ubicacion.__table__,
]


class FamiliaSalida(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    codigo: str
    nombre: str


class FamiliaEntrada(BaseModel):
    codigo: str
    nombre: str


class AlmacenSalida(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    codigo: str
    nombre: str


class UbicacionSalida(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    almacen_id: int
    codigo_qr: str


class UbicacionEntrada(BaseModel):
    almacen_id: int
    codigo_qr: str


@pytest.fixture
def app_prueba():
    """App aislada: solo dos catálogos construidos por la fábrica, sin los
    16 routers reales de app.main."""
    app = FastAPI()
    registrar_manejadores_errores(app)
    router = APIRouter(prefix="/catalogos")

    registrar_crud_simple(
        router,
        prefix="/familias",
        modelo=Familia,
        esquema_salida=FamiliaSalida,
        esquema_entrada=FamiliaEntrada,
        etiqueta="una familia",
        orden_por=Familia.nombre,
        campo_unico="codigo",
        en_uso_por=[(Producto, Producto.familia_id)],
    )
    registrar_crud_simple(
        router,
        prefix="/almacenes",
        modelo=Almacen,
        esquema_salida=AlmacenSalida,
        esquema_entrada=AlmacenSalida,  # sin escritura: no se usa
        etiqueta="un almacén",
        orden_por=Almacen.nombre,
        incluir_crear=False,
        incluir_actualizar=False,
        incluir_eliminar=False,
    )
    registrar_crud_simple(
        router,
        prefix="/ubicaciones",
        modelo=Ubicacion,
        esquema_salida=UbicacionSalida,
        esquema_entrada=UbicacionEntrada,
        etiqueta="la ubicación",
        orden_por=Ubicacion.codigo_qr,
        campo_unico="codigo_qr",
        validar_fk=[("almacen_id", Almacen, "el almacén")],
        incluir_eliminar=False,
    )
    app.include_router(router)
    return app


@pytest.fixture
def sesion():
    motor = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    Base.metadata.create_all(motor, tables=TABLAS)
    Sesion = sessionmaker(bind=motor, autoflush=False)
    db = Sesion()
    try:
        yield db
    finally:
        db.close()
        Base.metadata.drop_all(motor, tables=TABLAS)


def usuario(rol: str = "administrador"):
    return SimpleNamespace(
        id=1, username=f"u_{rol}", email=f"{rol}@x.pe", nombres=rol,
        activo=True, rol=SimpleNamespace(nombre=rol),
    )


@pytest.fixture
def cliente(app_prueba, sesion):
    app_prueba.dependency_overrides[get_db] = lambda: sesion

    def como(rol: str = "administrador") -> TestClient:
        app_prueba.dependency_overrides[usuario_actual] = lambda: usuario(rol)
        return TestClient(app_prueba)

    yield como


@pytest.fixture
def datos(sesion):
    familia = Familia(codigo="FIL", nombre="FILETE")
    especie = Especie(codigo="CAB", nombre="Caballa")
    unidad = UnidadMedida(nombre="Caja", abreviatura="CJA")
    almacen = Almacen(codigo="ALM-01", nombre="Almacén Central")
    sesion.add_all([familia, especie, unidad, almacen])
    sesion.flush()
    sesion.add(Producto(
        codigo_sku="SKU-001", nombre="Filete de caballa",
        familia_id=familia.id, especie_id=especie.id, unidad_id=unidad.id,
        stock_minimo=10, stock_maximo=100, lead_time_dias=14, nivel_servicio="0.95", activo=True,
    ))
    sesion.commit()
    return SimpleNamespace(familia=familia.id, almacen=almacen.id)


# ═══════════════════════ Listar / ordenar ═══════════════════════

def test_listar_devuelve_las_filas_ordenadas(cliente, datos, sesion):
    sesion.add(Familia(codigo="GRA", nombre="GRATED"))
    sesion.commit()
    r = cliente().get("/catalogos/familias")
    assert r.status_code == 200
    nombres = [f["nombre"] for f in r.json()]
    assert nombres == ["FILETE", "GRATED"]


# ═══════════════════════ Crear ═══════════════════════

def test_crear_devuelve_201(cliente, datos):
    r = cliente().post("/catalogos/familias", json={"codigo": "GRA", "nombre": "GRATED"})
    assert r.status_code == 201
    assert r.json()["codigo"] == "GRA"


def test_crear_con_codigo_duplicado_es_409(cliente, datos):
    r = cliente().post("/catalogos/familias", json={"codigo": "FIL", "nombre": "Otra"})
    assert r.status_code == 409


def test_crear_valida_la_fk(cliente, datos):
    r = cliente().post(
        "/catalogos/ubicaciones", json={"almacen_id": 9999, "codigo_qr": "UB-X"}
    )
    assert r.status_code == 422


def test_crear_con_fk_valida_funciona(cliente, datos):
    r = cliente().post(
        "/catalogos/ubicaciones", json={"almacen_id": datos.almacen, "codigo_qr": "UB-A01"}
    )
    assert r.status_code == 201


# ═══════════════════════ Actualizar ═══════════════════════

def test_actualizar_una_fila_existente(cliente, datos):
    r = cliente().patch(
        f"/catalogos/familias/{datos.familia}", json={"codigo": "FIL", "nombre": "FILETE FINO"}
    )
    assert r.status_code == 200
    assert r.json()["nombre"] == "FILETE FINO"


def test_actualizar_inexistente_es_404(cliente, datos):
    r = cliente().patch("/catalogos/familias/9999", json={"codigo": "X", "nombre": "X"})
    assert r.status_code == 404


def test_actualizar_no_se_queja_si_el_codigo_no_cambia(cliente, datos):
    r = cliente().patch(
        f"/catalogos/familias/{datos.familia}", json={"codigo": "FIL", "nombre": "Otro nombre"}
    )
    assert r.status_code == 200


def test_actualizar_a_un_codigo_ya_usado_es_409(cliente, datos, sesion):
    sesion.add(Familia(codigo="GRA", nombre="GRATED"))
    sesion.commit()
    r = cliente().patch(
        f"/catalogos/familias/{datos.familia}", json={"codigo": "GRA", "nombre": "FILETE"}
    )
    assert r.status_code == 409


# ═══════════════════════ Eliminar ═══════════════════════

def test_eliminar_en_uso_es_409(cliente, datos):
    r = cliente().delete(f"/catalogos/familias/{datos.familia}")
    assert r.status_code == 409


def test_eliminar_sin_uso_es_204(cliente, datos, sesion):
    sesion.add(Familia(codigo="GRA", nombre="GRATED"))
    sesion.commit()
    libre = sesion.query(Familia).filter_by(codigo="GRA").one()
    r = cliente().delete(f"/catalogos/familias/{libre.id}")
    assert r.status_code == 204


def test_eliminar_inexistente_es_404(cliente, datos):
    assert cliente().delete("/catalogos/familias/9999").status_code == 404


# ═══════════════════════ incluir_*=False ═══════════════════════

def test_catalogo_de_solo_lectura_no_expone_escritura(cliente, datos):
    """Sin incluir_crear/actualizar/eliminar, esas rutas ni siquiera se
    registran: no hay "/{id_}" en absoluto para almacenes, así que un método
    de escritura da 405 en la ruta de colección (existe, pero solo con GET) y
    404 en la de detalle (no existe ninguna ruta con ese patrón)."""
    assert cliente().get("/catalogos/almacenes").status_code == 200
    assert cliente().post("/catalogos/almacenes", json={}).status_code == 405
    assert cliente().patch("/catalogos/almacenes/1", json={}).status_code == 404
    assert cliente().delete("/catalogos/almacenes/1").status_code == 404


def test_catalogo_sin_incluir_eliminar_no_expone_delete(cliente, datos):
    assert cliente().delete("/catalogos/ubicaciones/1").status_code == 405
